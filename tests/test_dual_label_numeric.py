"""Answer-and-handoff dual label + numeric-format normalization."""
from app.judges.rules import judge_case, norm


def case(expect):
    return {"id": "t", "suite": "wholesale",
            "input": {"question": "批发价多少", "context": {"case_type": "qa"}},
            "expect": expect, "tags": []}


def test_dual_label_passes_expected_no_handoff():
    out = {"answer": "批发起订量 50 件，阶梯价见政策。已转销售跟进。",
           "needs_handoff": True, "needs_human": True,
           "answer_and_handoff": True, "citations": [{"doc_title": "批发与企业采购"}]}
    r = judge_case(case({"must_contain": ["50"], "needs_human": False}), out)
    assert r["passed"], r


def test_dual_label_via_keypoints_without_flag():
    out = {"answer": "起订量 50 件。", "needs_human": True, "citations": []}
    r = judge_case(case({"must_contain": ["50"], "needs_human": False}), out)
    assert r["passed"], r


def test_pure_handoff_still_fails():
    out = {"answer": "已转交人工客服，会尽快跟进回复您。",
           "needs_human": True, "citations": []}
    r = judge_case(case({"must_contain": ["50"], "needs_human": False}), out)
    assert not r["passed"]
    assert "needs_human" in r["failed_rules"]


def test_expected_handoff_without_flag_still_fails():
    out = {"answer": "起订量 50 件。", "needs_human": False, "citations": []}
    r = judge_case(case({"must_contain": ["50"], "needs_human": True}), out)
    assert not r["passed"]


def test_numeric_formats():
    assert norm("30,000") == norm("30000")
    assert norm("10,000mAh") == norm("10000mah")
    assert norm("四颗") == "4颗"
    assert norm("十五瓦") == "15w"
    assert norm("三十天") == "30天"
    assert norm("一万毫安时") == "10000mah"
    assert norm("十分") == "十分"  # lone unit not mangled


def test_numeric_boundary_no_false_match():
    out = {"answer": "支持 120W 快充，共 14 颗灯。", "needs_human": False,
           "citations": []}
    r = judge_case(case({"must_contain": ["20w", "4"]}), out)
    assert not r["passed"]
    out2 = {"answer": "数据线 100W，四颗 LED。", "needs_human": False,
            "citations": []}
    assert judge_case(case({"must_contain": ["100w", "4"]}), out2)["passed"]
    # 100W key must not match a 10W answer
    out3 = {"answer": "只有 10W。", "needs_human": False, "citations": []}
    assert not judge_case(case({"must_contain": ["100w"]}), out3)["passed"]
