import pytest

from brand_matching import is_mentioned


@pytest.mark.parametrize("names, text", [
    (["Intuit QuickBooks", "QuickBooks"], "Popular options include QuickBooks and Xero."),
    (["Royal Shakespeare Company (RSC)"], "See a play by the Royal Shakespeare Company."),
    (["Royal Shakespeare Company (RSC)"], "The RSC is based in Stratford-upon-Avon."),
    (["Resi"], "Resi's architects can help with a loft conversion."),
    (["QuickBooks"], "Try **quickbooks** or _QuickBooks_."),
    (["Royal Shakespeare Company"], "the Royal Shakespeare\nCompany"),
    (["Sainsbury's"], "Sainsbury’s sells it."),
    (["Yahoo!"], "I would use Yahoo! for that."),
    (["Royal Society for the Protection of Birds (RSPB)"], "Ask the RSPB."),
])
def test_finds_brand(names, text):
    assert is_mentioned(names, text)


@pytest.mark.parametrize("names, text", [
    (["Resi"], "Compare residential architects near you."),
    (["Intuit QuickBooks", "QuickBooks"], "Intuit also makes TurboTax and Mailchimp."),
    # The bracketed part isn't an abbreviation of the name, so it isn't a match
    (["Sage (UK)"], "The best accounting software in the UK is Xero."),
    (["FreeAgent (NatWest)"], "NatWest offers business bank accounts."),
    (["", "  "], "Any answer at all."),
])
def test_does_not_find_brand(names, text):
    assert not is_mentioned(names, text)
