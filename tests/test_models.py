import pytest

from anime_cli.models import Episode


@pytest.mark.parametrize(
    ("number", "label"),
    [(0.0, "0"), (1.0, "1"), (12.5, "12.5"), (1155.0, "1155")],
)
def test_episode_label_has_no_trailing_zero(number, label):
    assert Episode(number=number).label == label
