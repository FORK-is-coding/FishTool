"""热点基础设施回归测试。"""
from modules.hotspot.risk_control import RequestBudget


def test_request_budget_429_backoff_is_capped():
    """429 退避从30秒指数增长并封顶10分钟。"""
    budget = RequestBudget()
    assert budget.report_429(0) == 30
    assert budget.report_429(4) == 480
    assert budget.report_429(5) == 600
