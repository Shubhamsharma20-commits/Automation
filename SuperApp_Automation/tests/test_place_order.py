"""pytest version of the order flow: one test per scenario in scenarios.json.

    pytest -s                 # all scenarios (waits 2 minutes between orders)
    pytest -s -k MLSQ         # one scenario  (SLSQ, SLMQ, MLSQ, MLMQ)
"""
import pytest

from core.order_flow import OrderPlacementFlow
from core.scenarios import load_scenarios

SCENARIOS = load_scenarios()


@pytest.fixture(scope="session")
def flow(api_client, settings):
    flow = OrderPlacementFlow(api_client, settings)
    flow.login()
    return flow


@pytest.mark.order_placement
@pytest.mark.parametrize("key", list(SCENARIOS), ids=list(SCENARIOS))
def test_place_order(key, flow, reporter):
    try:
        result = flow.place_order(SCENARIOS[key])
    except Exception as exc:
        reporter.write_summary({"passed": False, "scenario": key, "error": str(exc)})
        raise
    reporter.write_summary({"passed": True, **result})

    assert result["order_id"], "CREATE_ORDER did not return an orderId"
    assert result["customer_id"], "Login did not give a customerId"
    assert result["payment_completed"], f"Order {result['order_ref']} created but payment not completed"
    print(f"\nOrder placed: {result}")
