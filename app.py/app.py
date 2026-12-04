from __future__ import annotations

import io
import re
import time
from urllib.parse import urljoin, urlparse, parse_qs

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

BASE = "https://info.childcare.go.kr"
REGIONS = {"남양주시": "41360", "구리시": "41310", "하남시": "41450"}
LIST_URL = BASE + "/info_html5/pnis/search/NurseryNameSlL.jsp"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ChildcareSportsSearch/1.0)"}

st.set_page_config(page_title="어린이집 체육업체 찾기", page_icon="🏃", layout="wide")
st.title("🏃 어린이집 체육업체 찾기")
st.caption("보육통합정보시스템의 공개된 어린이집 정보를 조회해 체육 특별활동을 정리합니다.")

with st.expander("조회 기준과 결과 상태", expanded=False):
    st.markdown("""
- **체육 확인**: 특별활동 표에서 활동영역이 ‘체육’인 행을 찾았습니다.
- **체육 미등록**: 특별활동 운영 표는 확인했지만 체육 행은 없습니다.
- **특별활동 미운영**: 사이트가 ‘특별활동 미운영 어린이집입니다’라고 표시했습니다.
- **조회 오류 / 페이지 확인 필요**: 사이트 응답이나 페이지 구조를 확인하지 못했습니다.

휴지·일시정지 여부는 공식 자료에서 별도로 확인되지 않는 한 추정하지 않습니다. 사이트 구조 변경, 접속 제한에 따라 일부 조회가 실패할 수 있습니다.
""")

region = st.selectbox("지역을 선택하세요", list(REGIONS))
max_pages = st.number_input("목록 페이지 수", min_value=1, max_value=100, value=30, help="지역 내 어린이집이 많으면 페이지 수를 늘리세요. 페이지가 끝나면 자동으로 멈춥니다.")
run = st.button("어린이집 조회 시작", type="primary", use_container_width=True)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def get_soup(session: requests.Session, url: str):
    response = session.get(url, timeout=25)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding
    return BeautifulSoup(response.text, "html.parser"), response.url


def listing_url(code: str, page: int) -> str:
    params = {"ctprvn": "41000", "signgu": code, "crname": "", "areaAll": "", "searchYN": "Y"}
    if page > 1:
        params["pageIndex"] = str(page)
    return LIST_URL + "?" + requests.compat.urlencode(params)


def find_listing(soup: BeautifulSoup):
    candidates = []
    for table in soup.find_all("table"):
        text = clean(table.get_text(" ", strip=True))
        if "어린이집" in text and table.find("a", href=True):
            candidates.append(table)
    if not candidates:
        return []
    table = max(candidates, key=lambda t: len(t.find_all("tr")))
    headers = [clean(x.get_text(" ", strip=True)) for x in table.select("tr th")]
    results = []
    for tr in table.select("tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        if not cells or all(c.name == "th" for c in cells):
            continue
        link = tr.find("a", href=True)
        values = [clean(c.get_text(" ", strip=True)) for c in cells]
        name = clean(link.get_text(" ", strip=True)) if link else ""
        if not name or name in {"상세보기", "보기"}:
            name = next((v for v in values if "어린이집" in v and len(v) > 2), "")
        if not name:
            continue
        row = {headers[i]: values[i] for i in range(min(len(headers), len(values)))}
        results.append({"name": name, "url": urljoin(BASE, link["href"]) if link else "", "row": row, "list_text": " | ".join(values)})
    return results


def page_links(soup: BeautifulSoup, current: str):
    urls = []
    for a in soup.find_all("a", href=True):
        label = clean(a.get_text(" ", strip=True))
        href = urljoin(current, a["href"])
        if re.fullmatch(r"\d+", label) and "NurseryNameSlL" in href:
            urls.append(href)
    return list(dict.fromkeys(urls))


def activity_table(soup: BeautifulSoup):
    for table in soup.find_all("table"):
        caption = table.find("caption")
        cap = clean(caption.get_text(" ", strip=True)) if caption else ""
        if "특별활동" not in cap:
            continue
        headers = [clean(th.get_text(" ", strip=True)) for th in table.find_all("th")]
        rows = []
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if not cells:
                continue
            vals = [clean(td.get_text(" ", strip=True)) for td in cells]
            row = {headers[i]: vals[i] for i in range(min(len(headers), len(vals)))}
            # Preserve all displayed cells even when the site uses grouped or blank headers.
            row["표 내용"] = " | ".join(vals)
            rows.append(row)
        return headers, rows
    return None, []


def special_pages(session: requests.Session, center_url: str):
    """Check the center page first, then its visible curriculum/special-activity links."""
    if not center_url:
        return [], "어린이집 상세 링크를 찾지 못했습니다."
    soup, final_url = get_soup(session, center_url)
    message = clean(soup.get_text(" ", strip=True))
    if "특별활동 미운영 어린이집입니다" in message:
        return [(final_url, soup, "미운영")], ""
    direct = activity_table(soup)
    if direct[0] is not None:
        return [(final_url, soup, "확인")], ""

    links = []
    for a in soup.find_all("a", href=True):
        label = clean(a.get_text(" ", strip=True))
        href = urljoin(final_url, a["href"])
        hint = (label + " " + href).lower()
        if any(k in hint for k in ("특별활동", "special", "activity", "curriculum", "program")):
            if urlparse(href).netloc.endswith("childcare.go.kr"):
                links.append(href)
    # Center pages commonly expose tabs with generic labels. Check same-site linked pages
    # conservatively and stop as soon as the target caption or official no-activity notice appears.
    if not links:
        for a in soup.find_all("a", href=True):
            href = urljoin(final_url, a["href"])
            if urlparse(href).netloc.endswith("childcare.go.kr") and href != final_url:
                if "Nursery" in href or "nursery" in href:
                    links.append(href)
    checked = set()
    for href in links[:12]:
        if href in checked:
            continue
        checked.add(href)
        try:
            child, child_url = get_soup(session, href)
            text = clean(child.get_text(" ", strip=True))
            if "특별활동 미운영 어린이집입니다" in text:
                return [(child_url, child, "미운영")], ""
            if activity_table(child)[0] is not None:
                return [(child_url, child, "확인")], ""
        except Exception:
            continue
    return [], "특별활동 표가 있는 페이지를 찾지 못했습니다."


def crawl(code: str, page_limit: int, progress, status):
    session = requests.Session()
    session.headers.update(HEADERS)
    centers, errors, visited = [], [], set()
    for page in range(1, int(page_limit) + 1):
        status.info(f"어린이집 목록 {page}페이지 확인 중…")
        try:
            soup, current = get_soup(session, listing_url(code, page))
            found = find_listing(soup)
            if not found:
                if page == 1:
                    errors.append({"단계": "목록", "주소": current, "오류": "어린이집 목록 표를 찾지 못했습니다. 사이트가 접속을 제한하거나 구조가 바뀌었을 수 있습니다."})
                break
            new_count = 0
            for item in found:
                key = item["url"] or item["name"]
                if key not in visited:
                    visited.add(key); centers.append(item); new_count += 1
            if new_count == 0:
                break
            numeric = page_links(soup, current)
            if page_limit > 1 and numeric and page >= max([int(re.search(r"(?:pageIndex=)(\d+)", u).group(1)) for u in numeric if re.search(r"(?:pageIndex=)(\d+)", u)] or [page]):
                # Explicit page links can reveal that the last page has been reached.
                if page >= max([int(clean(a.get_text())) for a in soup.find_all("a", href=True) if clean(a.get_text()).isdigit()] or [page]):
                    break
            progress.progress(min(1.0, page / int(page_limit)), text=f"목록 확인: {len(centers)}곳")
            time.sleep(0.15)
        except Exception as exc:
            errors.append({"단계": "목록", "주소": listing_url(code, page), "오류": str(exc)[:400]})
            break

    detail_rows, current_rows, vendor_rows = [], [], []
    total = max(1, len(centers))
    for i, center in enumerate(centers, 1):
        status.info(f"특별활동 확인 중… {i}/{len(centers)} · {center['name']}")
        base = {"지역": region, "어린이집명": center["name"], "어린이집 상세주소": center["url"], **center["row"]}
        state, note = "페이지 확인 필요", ""
        try:
            pages, note = special_pages(session, center["url"])
            if pages and pages[0][2] == "미운영":
                state = "특별활동 미운영"
            elif pages:
                all_rows = []
                for page_url, page_soup, _ in pages:
                    _, rows = activity_table(page_soup)
                    for row in rows:
                        row.update({"지역": region, "어린이집명": center["name"], "어린이집 상세주소": center["url"], "특별활동 페이지": page_url})
                        all_rows.append(row)
                sports = [r for r in all_rows if "체육" in clean(" ".join(str(v) for k, v in r.items() if k not in ("표 내용", "특별활동 페이지", "어린이집 상세주소", "지역", "어린이집명")))]
                # If headers are unusual, also recognize the activity-area label in the preserved row text.
                if not sports:
                    sports = [r for r in all_rows if re.search(r"(^|[|\s])체육([|\s]|$)", r.get("표 내용", ""))]
                if sports:
                    state = "체육 확인"
                    detail_rows.extend(sports)
                    for r in sports:
                        vendor_rows.append({"지역": region, "어린이집명": center["name"], "활동영역": "체육", "체육업체명": next((v for k, v in r.items() if any(x in k for x in ("업체", "강사", "기관")) and v), ""), "프로그램": next((v for k, v in r.items() if any(x in k for x in ("프로그램", "활동명", "과목")) and v), r.get("표 내용", "")), "대상연령": next((v for k, v in r.items() if "연령" in k and v), ""), "수업시간": next((v for k, v in r.items() if "시간" in k and v), ""), "상태": state, "원문 표 내용": r.get("표 내용", ""), "특별활동 페이지": r.get("특별활동 페이지", "")})
                else:
                    state = "체육 미등록"
            else:
                state = "페이지 확인 필요"
        except Exception as exc:
            state, note = "조회 오류", str(exc)[:400]
            errors.append({"단계": "상세", "어린이집": center["name"], "주소": center["url"], "오류": note})
        base["조회 상태"] = state
        base["안내"] = note
        current_rows.append(base)
        progress.progress(i / total, text=f"상세 확인: {i}/{len(centers)}곳")
        time.sleep(0.15)
    return current_rows, detail_rows, vendor_rows, errors


def make_excel(current, detail, vendors, errors):
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(current).to_excel(writer, index=False, sheet_name="전체 어린이집 현황")
        pd.DataFrame(detail).to_excel(writer, index=False, sheet_name="체육 프로그램 상세")
        pd.DataFrame(vendors).to_excel(writer, index=False, sheet_name="체육업체 영업리스트")
        if errors:
            pd.DataFrame(errors).to_excel(writer, index=False, sheet_name="조회 오류")
    output.seek(0)
    return output.getvalue()

if run:
    progress = st.progress(0, text="조회 준비 중…")
    status = st.empty()
    current, detail, vendors, errors = crawl(REGIONS[region], int(max_pages), progress, status)
    st.session_state["result"] = (current, detail, vendors, errors, region)
    status.success("조회가 끝났습니다. 아래 상태와 오류를 확인하세요.")

if "result" in st.session_state:
    current, detail, vendors, errors, result_region = st.session_state["result"]
    a, b, c, d = st.columns(4)
    a.metric("목록 어린이집", len(current))
    b.metric("체육 확인", sum(x["조회 상태"] == "체육 확인" for x in current))
    c.metric("체육 미등록", sum(x["조회 상태"] == "체육 미등록" for x in current))
    d.metric("오류·확인 필요", sum(x["조회 상태"] in ("조회 오류", "페이지 확인 필요") for x in current))
    st.subheader("전체 어린이집 현황")
    st.dataframe(pd.DataFrame(current), use_container_width=True, hide_index=True)
    st.subheader("체육 프로그램 상세")
    st.dataframe(pd.DataFrame(detail), use_container_width=True, hide_index=True)
    st.subheader("체육업체 영업리스트")
    st.dataframe(pd.DataFrame(vendors), use_container_width=True, hide_index=True)
    if errors:
        with st.expander(f"조회 오류 ({len(errors)})"):
            st.dataframe(pd.DataFrame(errors), use_container_width=True, hide_index=True)
    st.download_button("엑셀 파일 다운로드 (.xlsx)", make_excel(current, detail, vendors, errors), file_name=f"{result_region}_어린이집_체육업체.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary")
