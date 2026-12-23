from benchmark_report_v2 import chain_rates


def test_prepared_report_is_in_success_denominator_but_preparation_is_not():
    rows = [
        {"scenario": "weekly_explicit_preprocessing", "complete_success": False, "partial_projects": 0},
        {"scenario": "weekly_after_explicit_preprocessing", "complete_success": True, "partial_projects": 4},
        {"scenario": "eight_projects_budget_stop", "complete_success": False, "partial_projects": 7},
        {"scenario": "eight_projects_resume", "complete_success": True, "partial_projects": 8},
    ]
    rates = chain_rates(rows)
    assert rates["valid_report_chains"] == 2
    assert rates["first_complete"] == 1
    assert rates["complete_after_one_explicit_resume"] == 2
    assert rates["initial_partial_available"] == 1
