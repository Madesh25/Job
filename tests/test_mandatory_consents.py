"""APPLY-16 (your rule, 21 Dec 21:10 IST, for every form): a consent box is ticked only when it
is mandatory; an optional one is left; each ticked box is named in the report."""

from jobengine.apply import form_bot, form_submit
from jobengine.apply.form_bot import Field, Result


def one(field):
    return form_bot.plan([field], {"first_name": "M"}, [])[0]


def test_a_required_privacy_box_is_ticked():
    zinkworks = Field("p", "checkbox", "Required. By submitting this application, I agree that "
                      "I have read the Privacy Policy")
    got = one(zinkworks)
    assert (got.value, got.source, got.option) == ("ticked (required)", "consent", 0)
    assert one(Field("g", "checkbox", "I consent to data processing", required=True)).value


def test_an_optional_marketing_box_is_left():
    got = one(Field("m", "checkbox", "Send me marketing news and job alerts"))
    assert got.value is None and got.note == form_bot.OPTIONAL_CONSENT


def test_a_required_box_about_marketing_is_ticked_and_named():
    field = Field("m", "checkbox", "I agree to receive marketing communications*")
    got = one(field)
    assert got.value == "ticked (required)"
    report = form_bot.report(Result(url="https://x.example/apply", answers=[got]))
    assert "I agree to receive marketing communications*: ticked (required) (a mandatory " \
           "consent: ticked (your rule))" in report


def test_the_rocket_id_box_waits_for_the_send():
    rocket = Field("r", "checkbox", "I'm creating a Rocket ID profile and I accept the Terms of "
                   "Service and Privacy Policy", required=True)
    assert one(rocket).value is None and one(rocket).note == form_bot.ROCKET_ID_NOTE


def test_sending_still_needs_your_privacy_switch():
    got = one(Field("p", "checkbox", "I agree to the privacy policy", required=True))
    assert form_submit.blockers([got], allowed_privacy=False) == [
        'a required consent box: "I agree to the privacy policy"', "the resume is not attached"]
    assert form_submit.blockers([got], allowed_privacy=True) == ["the resume is not attached"]
