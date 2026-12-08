"""A fake company career site (job page -> application form -> thank-you) for testing modules/external.py."""
from flask import Flask, request

app = Flask(__name__)
STATE = {"variant": "v1", "submissions": []}

JOB = """<html><body><div id="cookie" style="position:fixed;bottom:0">We use cookies <button onclick="this.parentNode.remove()">Accept all</button></div>
<h1>Backend Engineer</h1><p>Join us. Great team.</p><a class="cta-x1" href="/careers/apply/{jid}">Apply Now</a></body></html>"""

FORM = {
 "v1": """<html><body><h1>Apply</h1><form method="post" action="/careers/submit" enctype="multipart/form-data">
 <label for="fn">First name</label><input id="fn" name="first_name" required>
 <label for="ln">Last name</label><input id="ln" name="last_name" required>
 <label for="em">Email</label><input id="em" name="email" type="email" required>
 <label for="ph">Phone</label><input id="ph" name="phone" required>
 <label for="cv">Resume</label><input id="cv" name="resume" type="file" required>
 <label for="k8">How many years of Kubernetes experience do you have?</label><textarea id="k8" name="k8" required></textarea>
 <label><input type="checkbox" name="consent" required> I agree to the privacy policy</label>
 <button type="submit">Submit application</button></form></body></html>""",
}
# same fields, only the button wording changed -> the stored playbook's click can no longer be found
FORM["v2"] = FORM["v1"].replace("Submit application", "Send my details")


@app.route("/careers/job/<jid>")
def job(jid):
    return JOB.format(jid=jid)


@app.route("/careers/apply/<jid>")
def apply_page(jid):
    return FORM[STATE["variant"]]


@app.route("/careers/submit", methods=["POST"])
def submit():
    STATE["submissions"].append({"form": dict(request.form), "file": request.files["resume"].filename})
    return "<html><body><h1>Thank you for applying!</h1><p>We have received your application.</p></body></html>"
