from ifrsflow.validate import check_balance_sheet


def test_balanced():
    assert check_balance_sheet(100.0, 60.0, 40.0)


def test_small_rounding_error_ok():
    assert check_balance_sheet(1000.0, 600.0, 399.0)


def test_unbalanced_fails():
    assert not check_balance_sheet(100.0, 60.0, 20.0)
