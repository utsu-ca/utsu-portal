import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "dev_tools"))
from credentials import CredentialHandler, DevCredentialNames, otp_from_text  # noqa: E402


def test_dev_credential_names_are_shared_and_validated():
    names = DevCredentialNames()
    assert names.admin_email == "devadmin@dev-local.test"
    assert names.role_email("sap_finance") == "sap_finance@dev-local.test"
    assert names.applicant_email(3) == "applicant+3@dev-local.test"
    assert DevCredentialNames("example.test").admin_email == "devadmin@example.test"


def test_shared_handler_runs_request_read_exchange():
    seen = []
    handler = CredentialHandler()
    token = handler.sign_in(
        "applicant+1@dev-local.test",
        lambda email: seen.append(("request", email)),
        lambda email: seen.append(("read", email)) or "123456",
        lambda email, code: seen.append(("exchange", email, code)) or "token",
    )
    assert token == "token"
    assert seen == [
        ("request", "applicant+1@dev-local.test"),
        ("read", "applicant+1@dev-local.test"),
        ("exchange", "applicant+1@dev-local.test", "123456"),
    ]


def test_shared_handler_rejects_invalid_otp():
    handler = CredentialHandler()
    try:
        handler.sign_in(
            "devadmin@dev-local.test",
            lambda _email: None,
            lambda _email: "bad",
            lambda _email, _code: "token",
        )
    except ValueError as exc:
        assert "six digits" in str(exc)
    else:
        raise AssertionError("invalid OTP was accepted")


def test_otp_parser():
    assert otp_from_text("Your sign-in code is 123456") == "123456"
