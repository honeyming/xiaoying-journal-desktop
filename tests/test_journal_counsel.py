from app.journal_counsel import CounselMessage, JournalCounselor


def test_local_counsel_reflects_feeling_without_questions():
    service = JournalCounselor(model=None)

    result = service.respond(
        [
            CounselMessage(
                role="user",
                content="今天真的很累，也有点舍不得。",
            )
        ]
    )

    assert result["mode"] == "local"
    assert result["reply"]
    assert "?" not in result["reply"]
    assert "Owner" not in result["reply"]


class FakeCounselModel:
    def generate(self, _messages):
        return {"reply": "这份疲惫和不舍都很真实，先让它在这里停一会儿。"}


def test_cloud_counsel_requires_explicit_consent():
    service = JournalCounselor(model=FakeCounselModel())
    messages = [
        CounselMessage(role="user", content="今天心里很乱。")
    ]

    local = service.respond(messages)
    cloud = service.respond(messages, allow_cloud=True)

    assert local["mode"] == "local"
    assert cloud["mode"] == "cloud"
    assert cloud["reply"].startswith("这份疲惫")
