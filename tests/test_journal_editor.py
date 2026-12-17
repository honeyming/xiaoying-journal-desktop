from app.journal_editor import resolve_attachment_tokens


def test_resolves_new_post_tokens_by_upload_order():
    body = (
        "Before\n\n"
        "![River](attachment:local-client-a-0)\n\n"
        ':::gallery layout="carousel"\n'
        "![Tree](attachment:local-client-a-1)\n"
        ":::\n\n"
        "After"
    )
    resolved = resolve_attachment_tokens(
        body,
        client_entry_id="client-a",
        attachments=[{"id": "durable-a"}, {"id": "durable-b"}],
    )
    assert resolved == (
        "Before\n\n"
        "![River](attachment:durable-a)\n\n"
        ':::gallery layout="carousel"\n'
        "![Tree](attachment:durable-b)\n"
        ":::\n\n"
        "After"
    )


def test_unknown_or_out_of_range_token_is_preserved():
    body = "[File](attachment:local-client-a-2)"
    assert (
        resolve_attachment_tokens(
            body,
            client_entry_id="client-a",
            attachments=[{"id": "durable-a"}],
        )
        == body
    )


def test_binding_aliases_resolve_exact_recovered_slots():
    body = (
        "![Second](attachment:local-client-a-2)\n\n"
        "![First](attachment:local-client-a-0)"
    )
    resolved = resolve_attachment_tokens(
        body,
        client_entry_id="client-a",
        attachments=[{"id": "existing-1"}, {"id": "durable-2"}],
        attachment_aliases={
            "local-client-a-2": "durable-2",
            "local-client-a-0": "durable-0",
        },
    )
    assert resolved == (
        "![Second](attachment:durable-2)\n\n"
        "![First](attachment:durable-0)"
    )


def test_other_client_tokens_are_preserved():
    body = "![Photo](attachment:local-client-b-0)"
    assert (
        resolve_attachment_tokens(
            body,
            client_entry_id="client-a",
            attachments=[{"id": "durable-a"}],
        )
        == body
    )
