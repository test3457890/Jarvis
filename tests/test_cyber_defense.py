import json
from jarvis import cyber_defense


def test_ingest_pcst_report_redacts_and_prioritizes(tmp_path):
    report = {
        "toolkit": "PC-Security-Toolkit",
        "mode": "guest",
        "findings": [
            {"severity": "low", "status": "pass", "title": "Defender OK"},
            {"severity": "high", "status": "warn", "title": "SMB Port 445 listening", "detail": "token=ghp_1234567890abcdefghij1234567890"},
            {"severity": "critical", "status": "fail", "title": "BitLocker disabled on OS drive", "detail": "Unencrypted drive"},
        ],
    }
    p = tmp_path / "pcst_report.json"
    p.write_text(json.dumps(report), encoding="utf-8")

    res = cyber_defense.ingest_pcst_report(p)
    assert res["total_actionable"] == 2
    assert res["critical_or_high"] == 2
    assert res["findings"][0]["severity"] == "critical"
    assert "T1552" in res["findings"][0]["mitre"]
    assert "ghp_1234567890" not in res["findings"][1]["detail"]


def test_scan_secrets_and_triage_logs():
    cfg = "AWS_KEY=AKIAIOSFODNN7EXAMPLE\nNORMAL=hello\n"
    secrets = cyber_defense.scan_text_for_secrets(cfg)
    assert len(secrets) == 1
    assert secrets[0]["type"] == "AWS Access Key"

    logs = "\n".join([
        "Event 4625: Failed logon for user admin",
        "Event 7045: A new service was installed",
        "powershell.exe -EncodedCommand SQBFAFgA",
        "INFO: normal heartbeat",
    ])
    triaged = cyber_defense.triage_security_log(logs)
    assert triaged["lines_scanned"] == 4
    assert triaged["alert_count"] == 3
    assert any("T1110" in a["mitre"] for a in triaged["alerts"])


def test_audit_local_listening_ports():
    res = cyber_defense.audit_local_listening_ports()
    assert "loopback_count" in res
    assert "wildcard_or_lan_count" in res
