"""FETCH-08 (14 Dec): IrishJobs alerts shorten long titles, and Reperio's "Cloud DevOps
Engineer (AWS, EKS, Terr..." was saved so. The cut part goes."""

from jobengine.sweep.normalize import dedupe_key, saved_role, without_cut


def test_an_open_bracket_and_what_follows_go():
    assert saved_role("Cloud DevOps Engineer (AWS, EKS, Terr...", "Reperio") == \
        "Cloud DevOps Engineer"
    assert dedupe_key("Reperio Human Capital Ltd", "Cloud DevOps Engineer (AWS, EKS, Terr...",
                      "Dublin", "Ireland") == dedupe_key(
        "Reperio Human Capital Ltd", "Cloud DevOps Engineer", "Dublin", "Ireland")


def test_a_cut_last_word_goes_a_whole_one_stays():
    assert without_cut("Senior Site Reliability Engin...") == "Senior Site Reliability"
    assert without_cut("Cloud Engineer\u2026") == "Cloud Engineer"
    assert without_cut("Lead Platform Engineer ...") == "Lead Platform Engineer"


def test_titles_without_an_ellipsis_stay():
    for title in ("DevOps Engineer", "Platform/Devops Engineer", "Engineer (AWS, EKS)"):
        assert without_cut(title) == title
