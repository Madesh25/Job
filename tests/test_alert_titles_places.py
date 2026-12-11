"""F27-07 (7 Dec, Full test 2 B-01, your choices): /alertcheck dropped "Dev Ops Engineer C"
(Rabobank, Utrecht) and Meta's "Production Engineer" (Dublin) as titles not in scope, and
"DevOps Engineer | CowManager | Harmelen (Hybrid)" as a place not recognised."""

from jobengine.settings import load_settings
from jobengine.sweep.normalize import Rules, place, title_scope

RULES = Rules.from_config(load_settings("local", {}).sweep)


def test_dev_ops_with_a_space_and_production_engineer_are_in_scope():
    for title in ("Dev Ops Engineer C", "Production Engineer", "DevOps Engineer"):
        assert title_scope(title, RULES) is None, title
    assert title_scope("Production Engineering Manager", RULES) is not None  # still a manager
    assert title_scope("Java Developer", RULES) is not None


def test_harmelen_and_nearby_towns_are_in_the_netherlands():
    assert place("Harmelen (Hybrid)", RULES) == ("Netherlands", "Harmelen")
    assert place("Noordwijk, South Holland", RULES) == ("Netherlands", "Noordwijk")
    assert place("Leidschendam-Voorburg", RULES)[0] == "Netherlands"
