import pytest

from newsradar.textnorm import normalize_title, title_features


@pytest.mark.parametrize("raw, expected", [
    ("[속보] 국회 조희대 대법원장 탄핵소추단 발표…단장 서영교, 간사 박주민",
     "국회 조희대 대법원장 탄핵소추단 발표 단장 서영교 간사 박주민"),
    ("범여권 5당 ‘조희대 탄핵소추단’ 구성···단장 서영교·간사 박주민",
     "범여권 5당 조희대 탄핵소추단 구성 단장 서영교 간사 박주민"),
    ("한준호 행안장관 \"성과와 실적으로 보답할 것\"(종합)", "한준호 행안장관 성과와 실적으로 보답할 것"),
    ("[포토]차에서 내리는 장관", "차에서 내리는 장관"),
    ("삼성重, 美 해군과 MRO 협약 (005930)", "삼성重 美 해군과 mro 협약"),
    ("창신9구역 재개발 갈등 일단락[서울25]", "창신9구역 재개발 갈등 일단락"),
    ("【단독】ＡＢＣ 전자", "abc 전자"),  # 전각 문자는 NFKC로 반각이 된다
])
def test_normalize_title(raw, expected):
    assert normalize_title(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("[김용민의 그림마당]2026년 12월 15일", ""),
    ("[주식 매매 상위 종목 및 환율] 2026년 12월 14일자", ""),
    ("화성시, 위반건축물 양성화…17일부터", "화성시 위반건축물 양성화"),
    ("내년 1월 4일 정규 6집 발매", "내년 정규 6집 발매"),
    ("12월물 선물 만기", "12월물 선물 만기"),  # 뒤에 한글이 이어지면 날짜로 보지 않는다
])
def test_strips_dates(raw, expected):
    assert normalize_title(raw) == expected


def test_keeps_meaningful_parentheses():
    assert normalize_title("드라마(‘정가네’) 첫 방송") == "드라마 정가네 첫 방송"


def test_features_are_bigrams_within_words():
    assert title_features("조희대 탄핵") == {"조희", "희대", "탄핵"}
    # 조사가 붙어도 대부분 겹친다
    a, b = title_features("조희대 탄핵소추단"), title_features("조희대를 탄핵소추단이")
    assert len(a & b) / len(a) >= 0.8


def test_single_letter_words():
    assert title_features("李 대통령") == {"李", "대통", "통령"}
    assert title_features("a 1 대") == {"대"}
