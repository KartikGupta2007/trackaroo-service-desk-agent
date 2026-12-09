"""Registration numbers written out in the text."""
import pytest

from service_desk.vehicles import find_reg


@pytest.mark.parametrize("text,reg", [("Creta MH12 FZ 2674 hai", "MH12FZ2674"), ("ka-05-mh-1234", "KA05MH1234"),
                                      ("no plate here", None)])
def test_find_reg(text, reg):
    assert find_reg(text) == reg
