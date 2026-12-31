import pytest

from core.mail import transport
from core.mail.live import SMTPMailer
from core.mail.templates import (
    RenderedMessage,
    Template,
    TemplateError,
    load_live_template,
    load_template,
    list_templates,
    parse_template,
)

SETTINGS = transport.SmtpSettings(host="localhost", from_addr="elections@utsu.ca", from_name="UTSU", security="none", delay=0)


def test_render_and_missing():
    t = Template("t", "Hi {{ full_name }}", "Dear {{full_name}} of {{ division }}", "<p>{{ full_name }}</p>")
    out = t.render({"full_name": "A <b>", "division": "UC"})
    assert out.subject == "Hi A <b>" and out.html == "<p>A &lt;b&gt;</p>"
    assert t.missing_fields({"full_name": "x"}) == ["division"]
    with pytest.raises(TemplateError):
        t.render({"full_name": "x"})


def test_subject_cannot_inject_headers():
    t = Template("t", "Hi {{ n }}", "body")
    assert "\n" not in t.render({"n": "a\r\nBcc: x@y.ca"}).subject


def test_parse_requires_subject():
    with pytest.raises(TemplateError):
        parse_template("x", "no header here")
    with pytest.raises(TemplateError):
        parse_template("x", "From: a\n\nbody")


def test_live_verification_code_template_renders():
    rendered = load_live_template("verification_code").render(
        {"code": "123456", "expires_minutes": 10}
    )
    assert rendered.subject == "Your UTSU verification code"
    assert rendered.text == "Your code is 123456. It expires in 10 minutes.\n"
    assert "verification_code" in list_templates()
    assert load_template("verification_code") == load_live_template("verification_code")


def test_shared_smtp_sender_does_not_retry_an_uncertain_send(monkeypatch):
    class DisconnectingSMTP:
        sends = 0

        def __init__(self, *args, **kwargs):
            pass

        def ehlo(self):
            pass

        def send_message(self, msg):
            type(self).sends += 1
            raise transport.smtplib.SMTPServerDisconnected("connection lost after DATA")

        def quit(self):
            raise transport.smtplib.SMTPServerDisconnected("connection closed")

        def close(self):
            pass

    monkeypatch.setattr(transport.smtplib, "SMTP", DisconnectingSMTP)
    with transport.SmtpSender(SETTINGS) as sender:
        with pytest.raises(transport.smtplib.SMTPServerDisconnected):
            sender.send(transport.build_message(SETTINGS, "a@b.ca", RenderedMessage("s", "b")))
    assert DisconnectingSMTP.sends == 1


def test_remote_smtp_without_tls_is_rejected():
    settings = transport.SmtpSettings(host="smtp.example.com", from_addr="elections@utsu.ca", security="none")
    with pytest.raises(ValueError, match="without TLS"):
        settings.validate()


def test_smtp_mailer_uses_shared_transport_and_decodes_credentials(monkeypatch):
    seen = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout, context):
            seen.update(host=host, port=port, context=context)

        def ehlo(self):
            pass

        def login(self, username, password):
            seen["credentials"] = (username, password)

        def send_message(self, message):
            seen["message"] = message

        def quit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(transport.smtplib, "SMTP_SSL", FakeSMTP)
    mailer = SMTPMailer("smtps://us%40er:p%3Ass@smtp.example.com:2465", "elections@utsu.ca")
    mailer.send("ada@example.com", "Subject", "Body")

    assert seen["credentials"] == ("us@er", "p:ss")
    assert (seen["host"], seen["port"]) == ("smtp.example.com", 2465)
    assert seen["message"]["From"] == "elections@utsu.ca"
    assert seen["message"]["To"] == "ada@example.com"
    assert seen["message"].get_content() == "Body\n"


def test_portal_default_sender_remains_accepted_by_shared_transport():
    transport.SmtpSettings(host="localhost", from_addr="no-reply@localhost").validate()


def test_smtps_uses_verified_tls(monkeypatch):
    import ssl

    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout, context):
            captured["context"] = context

        def ehlo(self):
            pass

        def send_message(self, msg):
            pass

        def quit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(transport.smtplib, "SMTP_SSL", FakeSMTP)
    settings = transport.SmtpSettings(host="smtp.example.com", from_addr="elections@utsu.ca", security="ssl")
    with transport.SmtpSender(settings) as sender:
        sender.send(transport.build_message(settings, "a@b.ca", RenderedMessage("s", "b")))
    assert captured["context"].verify_mode == ssl.CERT_REQUIRED
    assert captured["context"].check_hostname

