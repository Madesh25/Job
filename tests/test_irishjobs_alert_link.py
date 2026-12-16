"""FETCH-04 (14 Dec, full test): both IrishJobs rows kept a long click.irishjobs.ie mail
tracking link. The job's address is encrypted inside it (not in the query FETCH-02 reads), and
IrishJobs is never opened by the bot. The board's search page for the title is saved instead."""

from jobengine.sweep.sources.gmail_alerts import GmailMessage, job_link, parse_alert, search_page

# The shape of the real link (14 Dec): path parts joined by "~~" or "~", nothing readable.
OPAQUE = ("https://click.irishjobs.ie/f/a/LHKRxDHu-9p1slEN_EGGgQ~~/AAAmIhA~/m7D5J5bXVS7Zvxd"
          "LLSI2uEacECPmOc_byiIPv3_fdNxh2cf5gOOYCIWyopcO2eS7JBgPIDTh1y4wi0yVrxecDX3Smfk~~")


def test_an_unreadable_tracking_link_becomes_the_search_page_for_the_title():
    assert job_link("IrishJobs.ie", OPAQUE, None, "DevOps Engineer") == \
        "https://www.irishjobs.ie/jobs/devops-engineer?sort=2"
    assert job_link("IrishJobs.ie", OPAQUE, None, "Senior Cloud/DevOps Engineer (AWS)") == \
        "https://www.irishjobs.ie/jobs/senior-cloud-devops-engineer-aws?sort=2"


def test_a_readable_address_and_other_boards_are_unchanged():
    readable = ("https://click.irishjobs.ie/f/a/AbC~~/AAQRxRA~/RgRn?url=https%3A%2F%2Fwww."
                "irishjobs.ie%2Fjob%2Fdevops-engineer%2Facme-job101234567")
    assert job_link("IrishJobs.ie", readable, None, "DevOps Engineer") == \
        "https://www.irishjobs.ie/job/devops-engineer/acme-job101234567"
    other = "https://click.example-board.com/f/a/AbC~~/xyz"
    assert job_link("Other", other, None, "DevOps Engineer") == other  # no search page known
    assert search_page("IrishJobs.ie", "  ") is None


def test_an_irishjobs_alert_saves_no_tracking_link():
    html = f"""<html><body><table>
      <tr><td><a href="{OPAQUE}">DevOps Engineer</a><br>Acme Cloud Ltd<br>Dublin</td></tr>
      <tr><td><a href="{OPAQUE}X">Site Reliability Engineer</a><br>Beta Ltd<br>Cork</td></tr>
    </table></body></html>"""
    message = GmailMessage(id="m1", sender="IrishJobs <alerts@irishjobs.ie>",
                           subject="Jobs for you", html=html)
    cfg = {"sender_boards": {"irishjobs.ie": "IrishJobs.ie"}}
    postings = parse_alert(message, cfg)
    assert [(p.title, p.url) for p in postings] == [
        ("DevOps Engineer", "https://www.irishjobs.ie/jobs/devops-engineer?sort=2"),
        ("Site Reliability Engineer",
         "https://www.irishjobs.ie/jobs/site-reliability-engineer?sort=2")]
    assert all("click." not in p.url for p in postings)
    assert postings[0].posting_id != postings[1].posting_id  # two jobs stay two
