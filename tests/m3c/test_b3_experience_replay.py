"""Small, fixed M3C→M3B rewrite set; not a general Chinese coverage claim."""

from pathlib import Path

import pytest

from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, page
from tests.support.b2 import opened, say


@pytest.mark.asyncio
async def test_ten_automatic_experience_rewrites_have_current_evidence(tmp_path: Path) -> None:
    pairs = (
        ("我第一次独立做成了蛋糕", "我之前说第一次独立做成了什么蛋糕？", "蛋糕"),
        ("我第一次独立做成了面包", "我之前说第一次独立做成了什么面包？", "面包"),
        ("我第一次拿到了结业证", "我之前说第一次拿到了什么证？", "结业证"),
        ("我第一次通过了驾照考试", "我之前说第一次通过了什么考试？", "驾照考试"),
        ("我第一次跑完了半程马拉松", "我之前说第一次跑完了什么？", "半程马拉松"),
        ("我第一次赢得了校内竞赛", "我之前说第一次赢得了什么竞赛？", "校内竞赛"),
        ("我终于完成了毕业设计", "我之前说终于完成了什么设计？", "毕业设计"),
        ("我第一次完成了实习答辩", "我之前说第一次完成了什么答辩？", "实习答辩"),
        ("我第一次考过了日语考试", "我之前说第一次考过了什么考试？", "日语考试"),
        ("我第一次通过了游泳测验", "我之前说第一次通过了什么测验？", "游泳测验"),
    )
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        for number, (source, _, _) in enumerate(pairs):
            await call(api, say(chat, f"experience-{number}", source))
        assert len(await page(api)) == 10
        results = []
        for number, (_, question, expected) in enumerate(pairs):
            response = await call(api, say(chat, f"rewrite-{number}", question))
            answer = response.get("memory_answer")
            assert isinstance(answer, dict)
            answer_text, references = answer.get("text"), answer.get("references")
            assert isinstance(references, list)
            supported = (
                answer.get("status") == "supported"
                and isinstance(answer_text, str)
                and expected in answer_text
            )
            results.append(supported)
            assert references if supported else not references
        assert sum(results) >= 9, f"automatic experience rewrite score: {sum(results)}/10"
