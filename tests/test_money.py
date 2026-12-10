from app.services.money import pct, rupees, split


def test_blueprint_example():
    # ₹180 order, ₹38 delivery, 20% commission, 2% gateway
    s = split(18000, 3800, 21800, 20, 2)
    assert s['seller'] == 14400
    assert s['rider'] == 3800
    assert s['commission'] == 3600
    assert s['gateway'] == 436
    assert s['platform'] == 3164
    assert s['seller'] + s['rider'] + s['platform'] + s['gateway'] == 21800


def test_complaint_refund_comes_off_goods():
    s = split(18000, 3800, 21800, 20, 2, complaint_refund_paise=5000)
    assert s['goods'] == 13000
    assert s['seller'] == 10400


def test_rounding_and_display():
    assert pct(333, 20) == 67
    assert rupees(21800) == '₹218'
    assert rupees(1850) == '₹18.50'
    assert rupees(-500) == '-₹5'
    assert rupees(12345600) == '₹123,456'
