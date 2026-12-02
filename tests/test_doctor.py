"""scripts/doctor.py: o diagnóstico mede a coisa — handshake MCP real e exit code honesto."""
import doctor


def test_report_failed_counts_only_required_fails():
    rep = doctor.Report()
    rep.add("a", "ok", "fine")
    rep.add("b", "warn", "meh", required=False)
    rep.add("c", "fail", "opcional quebrado", required=False)   # não derruba
    assert rep.failed == []
    rep.add("d", "fail", "obrigatório quebrado")                # derruba
    assert [c["check"] for c in rep.failed] == ["d"]


def _fake_server(tmp_path, body):
    """Um servidor MCP falso que responde tools/list com o que a gente mandar."""
    p = tmp_path / "fake_mcp.py"
    p.write_text(
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    line=line.strip()\n"
        "    if not line: continue\n"
        "    m=json.loads(line)\n"
        "    if m.get('id')==2:\n"
        f"        sys.stdout.write(json.dumps({body})+'\\n'); sys.stdout.flush()\n"
    )
    return str(p)


def test_mcp_handshake_parses_tools(tmp_path):
    body = {"jsonrpc": "2.0", "id": 2,
            "result": {"tools": [{"name": "recall_relevant"}, {"name": "get_facts"}]}}
    tools, err = doctor._mcp_handshake({}, server=_fake_server(tmp_path, body))
    assert err is None
    assert tools == ["recall_relevant", "get_facts"]


def test_mcp_handshake_reports_error_when_no_result(tmp_path):
    # servidor que nunca responde id=2 → erro visível, não "ok" falso
    body = {"jsonrpc": "2.0", "id": 99, "result": {}}
    tools, err = doctor._mcp_handshake({}, server=_fake_server(tmp_path, body))
    assert tools is None and "sem resposta" in err


def test_mcp_handshake_missing_server_is_error():
    tools, err = doctor._mcp_handshake({}, server="/nao/existe/mcp.py")
    assert tools is None and "ausente" in err
