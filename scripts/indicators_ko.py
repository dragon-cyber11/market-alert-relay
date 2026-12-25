# -*- coding: utf-8 -*-
"""경제지표 이름을 번역 API 없이 바로 한글로 바꾼다.

파이낸셜주스 지표 이름은 '나라 + 지표 + 기준(MoM/YoY/Final…)' 조합이라, 조각만
번역해 두고 이어 붙인다. 발표 순간에 몰리는 글(전체의 10~17%)이 번역을 기다리지
않고 나가고, 표현도 늘 같다. 모르는 이름이면 None -> 보통 번역으로 넘어간다.

  headline("US Core PCE Price Index MoM Actual 0.2% (Forecast 0.2%, Previous 0.3%)")
    -> "미국 근원 PCE 물가지수 전월 대비 실제 0.2% (예상 0.2%, 이전 0.3%)"
"""
import re

_AREA = {
    "US": "미국", "UK": "영국", "Eurozone": "유로존", "German": "독일", "French": "프랑스",
    "Italian": "이탈리아", "Spanish": "스페인", "Dutch": "네덜란드", "Swiss": "스위스",
    "Swedish": "스웨덴", "Norwegian": "노르웨이", "Russian": "러시아", "Turkish": "튀르키예",
    "Canadian": "캐나다", "Australian": "호주", "New Zealand": "뉴질랜드", "Japanese": "일본",
    "Chinese": "중국", "S. Korean": "한국", "South Korean": "한국", "Brazilian": "브라질",
    "Mexican": "멕시코", "Indian": "인도", "Austrian": "오스트리아", "Belgian": "벨기에",
    "Portuguese": "포르투갈", "Greek": "그리스", "Irish": "아일랜드", "Finnish": "핀란드",
    "Danish": "덴마크", "Polish": "폴란드", "Taiwanese": "대만",
    "Tokyo": "도쿄", "Bavaria": "독일 바이에른", "Saxony": "독일 작센", "Hesse": "독일 헤센",
    "Brandenburg": "독일 브란덴부르크", "Baden Wuerttemberg": "독일 바덴뷔르템베르크",
    "North Rhine": "독일 노르트라인", "North-Rhine": "독일 노르트라인",
    "BoC": "캐나다 중앙은행", "BoE": "영란은행", "ECB": "ECB", "PBoC": "중국 인민은행",
    "EIA": "EIA", "RBA": "호주중앙은행(RBA)", "RBNZ": "뉴질랜드중앙은행(RBNZ)", "BoJ": "일본은행",
}
_AREA_RE = re.compile(r"^(%s)\s+" % "|".join(
    re.escape(a) for a in sorted(_AREA, key=len, reverse=True)))

# 기준·단계를 나타내는 말. 어디에 끼어 있든 떼어 내 이름 뒤에 정해진 순서로 붙인다.
_STAGE = {"flash": "속보치", "prelim": "잠정", "prelim.": "잠정", "final": "확정", "revised": "수정",
          "rev": "수정", "rev.": "수정", "advance": "속보치", "adv.": "속보치"}
_BASIS = {"mom": "전월 대비", "yoy": "전년 대비", "qoq": "전분기 대비", "3m/3m": "3개월 전 대비",
          "ytd": "연초 이후"}
_ADJ = {"sa": "계절조정", "nsa": "비조정", "unadjusted": "비조정", "adjusted": "계절조정",
        "annualized": "연율", "annualised": "연율"}

_CORE = {k.strip(): v.strip() for k, v in (line.split("|") for line in """
cpi|소비자물가(CPI)
core cpi|근원 소비자물가(CPI)
cpi overall|소비자물가(CPI)
cpi overall nationwide|전국 소비자물가(CPI)
core cpi nationwide|전국 근원 소비자물가(CPI)
cpi trimmed mean|절사평균 소비자물가(CPI)
cpi median|중간값 소비자물가(CPI)
cpi trim|절사평균 소비자물가(CPI)
services cpi|서비스 소비자물가(CPI)
hicp|조화소비자물가(HICP)
ppi|생산자물가(PPI)
core ppi|근원 생산자물가(PPI)
service ppi|서비스 생산자물가(PPI)
ppi input prices|생산자물가(PPI) 투입
ppi output prices|생산자물가(PPI) 산출
wholesale price index|도매물가지수
rmpi|원자재 물가지수
import price|수입물가
import prices|수입물가
imports prices|수입물가
export price|수출물가
export prices|수출물가
food price index|식품 물가지수
pce price index|PCE 물가지수
core pce price index|근원 PCE 물가지수
pce prices|분기 PCE 물가
core pce prices|분기 근원 PCE 물가
gdp|GDP
real gdp|실질 GDP
gdp estimate|GDP 추정치
expenditure gdp|지출 기준 GDP
mainland gdp|본토 GDP
gdp price index|GDP 물가지수
gdp deflator|GDP 디플레이터
retail sales|소매판매
core retail sales|근원 소매판매
real retail sales|실질 소매판매
large scale retail sales|대형 소매점 판매
chain store sales|체인스토어 매출
brc retail sales|BRC 소매판매
redbook|레드북 소매판매
wholesale sales|도매판매
manufacturing sales|제조업 판매
industrial sales|산업 매출
industrial production|산업생산
industrial output|산업생산
manufacturing production|제조업 생산
manufacturing output|제조업 생산
capacity utilization|설비가동률
construction output|건설 생산
construction work done|건설 완료 공사
services|서비스업 생산
industrial orders|산업 수주
core machinery orders|근원 기계수주
durable goods|내구재 주문
core durable goods|근원 내구재 주문
durable goods orders|내구재 주문
factory orders|공장 주문
business inventories|기업재고
wholesale inventories|도매재고
retail inventories|소매재고
retail inventories ex-auto|소매재고(자동차 제외)
leading index change|경기선행지수
leading indicator change|경기선행지수
chicago national activity index|시카고 연은 국가활동지수
industrial profit|공업기업 이익
gross company profits|기업 총이익
business investment|기업투자
capital expenditure|설비투자
building capex|건설 설비투자
urban investment|도시 고정자산투자
unemployment rate|실업률
unemployment change|실업자 수 변화
unemployment total|실업자 수
employment change|고용 변화
participation rate|경제활동참가율
labor force participation|경제활동참가율
nonfarm payrolls|비농업 고용
non-farm payrolls|비농업 고용
private payrolls|민간 고용
manufacturing payrolls|제조업 고용
government payrolls|정부 고용
adp employment change|ADP 민간고용
adp wkly employment change|ADP 주간 민간고용
initial jobless claims|신규 실업수당 청구
continued jobless claims|연속 실업수당 청구
jolts job openings|JOLTS 구인건수
challenger layoffs|챌린저 감원
jobs/applicants ratio|유효구인배율
average earnings|평균임금
average weekly earnings|주간 평균임금
average hourly earnings|시간당 평균임금
average cash earnings|현금급여 총액
average earnings (ex-bonus)|평균임금(보너스 제외)
average workweek hrs|주당 평균 근로시간
labor costs|단위노동비용
labour costs|노동비용
productivity|노동생산성
labor productivity rate|노동생산성
personal income|개인소득
consumer spending|개인지출
real personal consumption|실질 개인소비
consumer credit|소비자신용
manufacturing pmi|제조업 PMI
mfg pmi|제조업 PMI
services pmi|서비스업 PMI
service pmi|서비스업 PMI
composite pmi|종합 PMI
comp pmi|종합 PMI
construction pmi|건설업 PMI
s&p manufacturing pmi|S&P 제조업 PMI
s&p services pmi|S&P 서비스업 PMI
s&p composite pmi|S&P 종합 PMI
ism manufacturing pmi|ISM 제조업 PMI
ism mfg. employment index|ISM 제조업 고용지수
ism mfg. new orders index|ISM 제조업 신규주문지수
ism mfg. prices paid|ISM 제조업 가격지수
ism services pmi|ISM 서비스업 PMI
ism services employment|ISM 서비스업 고용지수
ism services new orders|ISM 서비스업 신규주문지수
ism services prices paid|ISM 서비스업 가격지수
chicago pmi|시카고 PMI
philly fed business index|필라델피아 연은 제조업지수
ny fed manufacturing|뉴욕 연은 제조업지수
richmond fed comp. index|리치먼드 연은 종합지수
dallas fed mfg. bus. index|댈러스 연은 제조업지수
kansas city fed composite index|캔자스시티 연은 종합지수
kansas city fed manufacturing|캔자스시티 연은 제조업지수
ny fed 1 yr inflation expectations|뉴욕 연은 1년 기대인플레이션
consumer confidence|소비자신뢰지수
consumer sentiment|소비자심리지수
cb consumer confidence|콘퍼런스보드 소비자신뢰지수
gfk consumer sentiment|GfK 소비자심리지수
university michigan sentiment|미시간대 소비자심리지수
university michigan conditions|미시간대 현재상황지수
university michigan expectations|미시간대 기대지수
university michigan 1 yr inflation|미시간대 1년 기대인플레이션
university michigan 5 yr inflation|미시간대 5년 기대인플레이션
business confidence|기업신뢰지수
manufacturing confidence|제조업 신뢰지수
mfg business confidence|제조업 신뢰지수
business climate mfg|제조업 경기지수
business climate overall|기업 경기지수
business barometer|기업경기 바로미터
business survey index|대기업 경기판단지수(BSI)
economy watchers poll|경기관측 조사
tankan big mfg index|단칸 대형 제조업지수
tankan big non-mfg index|단칸 대형 비제조업지수
nab business conditions|NAB 기업여건지수
nab business confidence|NAB 기업신뢰지수
nfib business optimism index|NFIB 중소기업 낙관지수
nahb housing market index|NAHB 주택시장지수
nbnz business outlook|ANZ 기업전망
nbnz own activity|ANZ 자사활동 전망
ifo business climate|IFO 기업환경지수
ifo current conditions|IFO 현재상황지수
ifo expectations|IFO 기대지수
zew economic sentiment|ZEW 경기기대지수
zew current conditions|ZEW 현재상황지수
zew survey expectations|ZEW 경기기대지수
zew expectations|ZEW 경기기대지수
sentix investor confidence index|센틱스 투자자신뢰지수
kof indicator|KOF 경기선행지수
cbi distributive trades|CBI 유통업 판매지수
cbi orders|CBI 산업주문지수
rics housing survey|RICS 주택가격 조사
trade balance|무역수지
total trade balance|무역수지
international trade balance|무역수지
annual trade bal.|연간 무역수지
trade balance eu|대EU 무역수지
non-eu trade balance|비EU 무역수지
goods trade balance|상품 무역수지
goods trade balance non-eu|비EU 상품 무역수지
exports|수출
imports|수입
current account|경상수지
current account balance|경상수지
current account bal|경상수지
current account yen|경상수지
budget balance|재정수지
federal budget balance|연방 재정수지
psnb ex banks|공공부문 순차입(은행 제외)
tic long-term transactions|TIC 장기증권 순매수
overall net capital flows|TIC 순자본유입
foreign bond investment|해외 채권 순매수
foreign stock investment|해외 주식 순매수
foreign investment japanese bonds|외국인 일본 채권 순매수
foreign investment japanese stocks|외국인 일본 주식 순매수
monetary base|본원통화
bank lending|은행 대출
money-m3 annual growth|M3 통화량 증가율
m4 money supply|M4 통화량
loans to households|가계대출
loans to non financial firms|기업대출
private sector credit|민간신용
housing credit|주택신용
mortgage approvals|모기지 승인 건수
mortgage lending|모기지 대출
housing starts|주택착공
house starts,|주택착공
housing starts change|주택착공 증감
building permits|건축허가
building permits change|건축허가 증감
building approvals|건축승인
building consents|건축승인
new home sales - units|신규주택판매
new home sales|신규주택판매
new home sales change|신규주택판매 증감
existing home sales|기존주택판매
existing home sales change|기존주택판매 증감
pending home sales change|잠정주택판매
pending homes index|잠정주택판매지수
house price index|주택가격지수
new house prices|신규주택 가격
caseshiller 20|케이스실러 20개 도시 주택가격
mba mortgage applications|MBA 모기지 신청
mba 30-yr mortgage rate|MBA 30년 모기지 금리
visitor arrivals|입국자 수
external migration & visitors|순이민·방문자
crude oil inventories|원유 재고
crude cushing inventories|쿠싱 원유 재고
gasoline inventories|휘발유 재고
distillate inventories|증류유 재고
natural gas change bcf|천연가스 재고 변화(BCF)
api crude stock change|API 원유 재고
api cushing stock change|API 쿠싱 원유 재고
api gasoline stock change|API 휘발유 재고
api distillate stock change|API 증류유 재고
baker hughes oil rig count|베이커휴즈 원유 시추기 수
baker hughes total rig count|베이커휴즈 전체 시추기 수
wasde corn end stocks|WASDE 옥수수 기말재고
wasde cotton end stocks|WASDE 면화 기말재고
wasde soybean end stocks|WASDE 대두 기말재고
wasde wheat end stocks|WASDE 밀 기말재고
aig construction index|호주 AIG 건설업지수
aig manufacturing index|호주 AIG 제조업지수
interest rate decision|기준금리 결정
interest rate|기준금리
rate decision|기준금리 결정
bank rate|기준금리
deposit rate|예금금리
cash rate|기준금리
key policy rate|기준금리
riksbank rate|기준금리
weekly repo rate|기준금리(1주 레포)
bank of korea base rate|한국은행 기준금리
fomc meeting minutes|FOMC 의사록
fomc rate statement|FOMC 성명
fomc rate statement & sep|FOMC 성명 및 점도표(SEP)
rate statement|통화정책 성명
treasury qra|재무부 국채발행계획(QRA)
treasury qra estimates|재무부 자금조달 추정
holiday|휴장
interest rate 1 yr|1년 대출우대금리(LPR)
interest rate 5 yr|5년 대출우대금리(LPR)
mpc vote cut|금리 인하 표
mpc vote hike|금리 인상 표
mpc vote unchanged|금리 동결 표
fed median rate forecast (current)|연준 점도표 올해 말 중간값
fed median rate forecast (next yr)|연준 점도표 내년 말 중간값
fed median rate forecast (next 2 yrs)|연준 점도표 2년 뒤 중간값
fed median rate forecast (next 3 yrs)|연준 점도표 3년 뒤 중간값
fed median rate forecast (long run)|연준 점도표 장기 중간값
""".strip().splitlines())}

# 국채 입찰: "US 10-Year Note High Yield", "German 5 Yr Bobl Bid-to-Cover", "US 3-Month Awarded High"
_AUCTION = re.compile(
    r"^(\d+)[- ](Year|Yr|Month|Week)s?\s*(Note|Bond|Bill|TIPS|Bund|Bobl|Schatz|Gilt)?\s*"
    r"(High Yield|Yield|Awarded High|Bid-to-Cover)$", re.I)
_UNIT = {"year": "년물", "yr": "년물", "month": "개월물", "week": "주물"}
_PAPER = {"tips": "물가연동국채"}

_DATA = re.compile(r"^(.+?) Actual (\S+) \(Forecast (.+?), Previous (.+?)\)$")


def name(title):
    """지표 이름 -> 한글. 모르는 이름이면 None."""
    t = re.sub(r"\s+", " ", (title or "").strip())
    area = ""
    m = _AREA_RE.match(t)
    if m:
        area, t = _AREA[m.group(1)], t[m.end():]
    a = _AUCTION.match(t)
    if a and area:
        what = "응찰률" if a.group(4).lower() == "bid-to-cover" else "낙찰금리"
        paper = _PAPER.get((a.group(3) or "").lower(), "국채")
        return "%s %s%s %s 입찰 %s" % (area, a.group(1), _UNIT[a.group(2).lower()], paper, what)

    rest, stage, basis, adj = [], [], [], []
    for w in t.split(" "):
        k = w.lower()
        for table, out in ((_STAGE, stage), (_BASIS, basis), (_ADJ, adj)):
            if k in table:
                out.append(table[k])
                break
        else:
            rest.append(w)
    core = _CORE.get(" ".join(rest).lower())
    if core is None:
        return None
    # "Bank of Korea Base Rate" 처럼 나라 이름이 따로 없는 것은 이름 자체에 들어 있다
    out = " ".join([x for x in [area, core] if x] + stage + basis)
    return out + ("(%s)" % "·".join(adj) if adj else "")


def headline(text):
    """'○○ Actual X (Forecast Y, Previous Z)' 형식이면 한글 문장, 아니면 None."""
    m = _DATA.match((text or "").strip())
    ko = name(m.group(1)) if m else None
    return "%s 실제 %s (예상 %s, 이전 %s)" % ((ko,) + m.groups()[1:]) if ko else None
