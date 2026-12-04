total_pages = math.ceil(total / 10) if total else int(page_limit)from __future__ import annotations

import io
import math
import re
import shutil
import time
from urllib.parse import urlencode

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE = "https://info.childcare.go.kr"
LIST_URL = BASE + "/info_html5/pnis/search/NurseryNameSlL.jsp"
REGIONS = {"남양주시": "41360", "구리시": "41310", "하남시": "41450"}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ChildcareSportsSearch/1.0)"}

st.set_page_config(page_title="어린이집 체육업체 찾기", page_icon="🏃", layout="wide")
st.title("🏃 어린이집 체육업체 찾기")
st.caption("보육통합정보시스템의 공개 어린이집 정보를 확인해 체육 특별활동을 정리합니다.")

with st.expander("조회 기준과 결과 상태", expanded=False):
    st.markdown("""
- **체육 확인**: 특별활동 표에서 활동영역이 체육인 행을 찾았습니다.
- **체육 미등록**: 특별활동 표는 읽었지만 체육 행이 없습니다.
- **특별활동 미운영**: 공식 페이지에서 미운영 문구를 확인했습니다.
- **조회 오류 / 페이지 확인 필요**: 목록 또는 상세 페이지를 확인하지 못했습니다.

휴지·일시정지 여부는 공식 자료로 확인되지 않으면 표시하지 않습니다. 조회 중 오류가 나면 오류 표에서 해당 어린이집과 이유를 확인하세요.
""")

region = st.selectbox("지역을 선택하세요", list(REGIONS))
page_limit = st.number_input("목록 페이지 수", min_value=1, max_value=100, value=100, help="한 페이지에 어린이집 10곳이 표시됩니다. 전체 조회가 필요하면 100으로 두세요.")
run = st.button("어린이집 조회 시작", type="primary", use_container_width=True)


def listing_page_url(code: str) -> str:
    params = {"ctprvn": "41000", "signgu": code, "crname": "", "areaAll": "", "searchYN": "Y"}
    return LIST_URL + "?" + urlencode(params)


def parse_listing(page_html: str):
    soup = BeautifulSoup(page_html, "html.parser")
    centers = []
    for tr in soup.select("#divListArea tr"):
        link = next((a for a in tr.find_all("a", href=True) if "STCODE_POP=" in a["href"]), None)
        if not link:
            continue
        match = re.search(r"STCODE_POP=([A-Za-z0-9]+)", link["href"])
        name = " ".join(link.get_text(" ", strip=True).split())
        if match and name:
            centers.append({"id": match.group(1), "name": name})
    text = " ".join(soup.get_text(" ", strip=True).split())
    total_match = re.search(r"총\s*검색\s*결과\s*:\s*([\d,]+)", text)
    total = int(total_match.group(1).replace(",", "")) if total_match else None
    return centers, total


def open_official_browser():
    executable = shutil.which("chromium") or shutil.which("chromium-browser")
    if not executable:
        raise RuntimeError("브라우저 실행 환경을 찾지 못했습니다. 잠시 후 다시 시도해 주세요.")
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(
        executable_path=executable,
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage"],
    )
    context = browser.new_context(locale="ko-KR")
    return playwright, browser, context


def collect_centers(code: str, page_limit: int, progress, status):
    playwright = browser = context = page = None
    centers, errors = [], []
    seen = set()
    try:
        playwright, browser, context = open_official_browser()
        page = context.new_page()
        page.goto(listing_page_url(code), wait_until="domcontentloaded", timeout=60000)
        page.get_by_role("link", name="조회", exact=True).click(timeout=20000)
        page.wait_for_timeout(1200)
        first, total = parse_listing(page.content())
        if not first:
            return [], [{"단계": "목록", "오류": "공식 목록이 표시되지 않았습니다. 사이트 연결 또는 페이지 구조를 확인해 주세요."}]
        total_pages = math.ceil(total / 10) if total else int(page_limit)
        pages_to_read = int(page_limit)
        for page_no in range(1, pages_to_read + 1):
            if page_no > 1:
                selector = f"a[title='{page_no} 페이지']"
                target = page.locator(selector).first
                if target.count() == 0:
                    next_link = page.locator("a[title='다음 페이지']").first
                    if next_link.count() == 0:
                        break
                    next_link.click(timeout=15000)
                    page.wait_for_timeout(500)
                    target = page.locator(selector).first
                if target.count() == 0:
                    errors.append({"단계": "목록", "페이지": page_no, "오류": "페이지 이동 링크를 찾지 못했습니다."})
                    break
                target.click(timeout=15000)
                page.wait_for_timeout(400)
            found, _ = parse_listing(page.content())
            if not found:
                break
            for item in found:
                if item["id"] not in seen:
                    seen.add(item["id"])
                    centers.append(item)
            status.info(f"어린이집 목록 확인 중… {page_no}/{pages_to_read}페이지 · {len(centers)}곳")
            progress.progress(page_no / max(1, pages_to_read), text=f"목록 확인: {len(centers)}곳")
        for cookie in context.cookies():
            pass
    except Exception as exc:
        errors.append({"단계": "목록", "오류": str(exc)[:500]})
    finally:
        if context:
            context.close()
        if browser:
            browser.close()
        if playwright:
            playwright.stop()
    return centers, errors


def activity_table(soup: BeautifulSoup):
    for table in soup.find_all("table"):
        caption = table.find("caption")
        caption_text = " ".join(caption.get_text(" ", strip=True).split()) if caption else ""
        if "특별활동" not in caption_text:
            continue
        headers = [" ".join(th.get_text(" ", strip=True).split()) for th in table.find_all("th")]
        rows = []
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if not cells:
                continue
            values = [" ".join(td.get_text(" ", strip=True).split()) for td in cells]
            row = {headers[i]: values[i] for i in range(min(len(headers), len(values)))}
            row["표 내용"] = " | ".join(values)
            rows.append(row)
        return headers, rows
    return None, []


def fetch_special_activity(session: requests.Session, center: dict):
    params = {
        "flag": "BB",
        "STCODE_POP": center["id"],
        "CRNAMETITLE": center["name"],
        "loginFlag": "Y",
    }
    url = BASE + "/info_html5/pnis/search/preview/ChildCareCurriculumSlPu.jsp?" + urlencode(params)
    response = session.get(url, timeout=30)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding
    soup = BeautifulSoup(response.text, "html.parser")
    text = " ".join(soup.get_text(" ", strip=True).split())
    if "특별활동 미운영 어린이집입니다" in text:
        return "특별활동 미운영", [], url, ""
    headers, rows = activity_table(soup)
    if headers is None:
        return "페이지 확인 필요", [], url, "특별활동 표를 읽지 못했습니다."
    sports = []
    for row in rows:
        area = next((value for key, value in row.items() if "활동영역" in key), "")
        if area.strip() == "체육":
            sports.append(row)
    return ("체육 확인" if sports else "체육 미등록"), sports, url, ""


def crawl(code: str, page_limit: int, progress, status):
    centers, errors = collect_centers(code, page_limit, progress, status)
    if not centers:
        return [], [], [], errors
    session = requests.Session()
    session.headers.update(HEADERS)
    current_rows, detail_rows, vendor_rows = [], [], []
    total = len(centers)
    for index, center in enumerate(centers, 1):
        status.info(f"특별활동 확인 중… {index}/{total} · {center['name']}")
        try:
            state, sports, detail_url, note = fetch_special_activity(session, center)
            if state == "체육 확인":
                for row in sports:
                    row.update({"지역": region, "어린이집명": center["name"], "특별활동 페이지": detail_url})
                    detail_rows.append(row)
                    vendor_rows.append({
                        "지역": region,
                        "어린이집명": center["name"],
                        "활동영역": "체육",
                        "체육업체명": next((v for k, v in row.items() if "업체명" in k and v), ""),
                        "프로그램": next((v for k, v in row.items() if "프로그램명" in k and v), ""),
                        "대상연령": next((v for k, v in row.items() if k == "구분" and v), ""),
                        "주당 운영횟수": next((v for k, v in row.items() if "주당" in k and v), ""),
                        "수업시간": next((v for k, v in row.items() if "운영시간" in k and v), ""),
                        "상태": state,
                        "특별활동 페이지": detail_url,
                    })
            elif state == "페이지 확인 필요":
                errors.append({"단계": "상세", "어린이집": center["name"], "주소": detail_url, "오류": note})
            current_rows.append({
                "지역": region,
                "어린이집명": center["name"],
                "어린이집 코드": center["id"],
                "조회 상태": state,
                "특별활동 페이지": detail_url,
                "안내": note,
            })
        except Exception as exc:
            current_rows.append({
                "지역": region,
                "어린이집명": center["name"],
                "어린이집 코드": center["id"],
                "조회 상태": "조회 오류",
                "특별활동 페이지": "",
                "안내": str(exc)[:400],
            })
            errors.append({"단계": "상세", "어린이집": center["name"], "오류": str(exc)[:400]})
        progress.progress(index / total, text=f"상세 확인: {index}/{total}곳")
        time.sleep(0.1)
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
    with st.spinner("공식 사이트에서 어린이집과 특별활동 정보를 확인합니다. 조회량에 따라 시간이 걸릴 수 있습니다."):
        current, detail, vendors, errors = crawl(REGIONS[region], int(page_limit), progress, status)
    st.session_state["result"] = (current, detail, vendors, errors, region)
    if current:
        status.success("조회가 끝났습니다. 상태와 오류를 확인하세요.")
    else:
        status.error("목록을 읽지 못했습니다. 조회 오류를 펼쳐 원인을 확인하세요.")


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
    if current:
        st.download_button(
            "엑셀 파일 다운로드 (.xlsx)",
            make_excel(current, detail, vendors, errors),
            file_name=f"{result_region}_어린이집_체육업체.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
