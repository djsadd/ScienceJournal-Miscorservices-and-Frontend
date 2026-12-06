import unittest

from app.ai_client import AIProviderError, ReviewSource, _validate_result, build_responses_content
from app.link_check import LinkResult
from app.manuscript import ImageAsset, ManuscriptBundle


class ValidateResultTests(unittest.TestCase):
    def valid_result(self):
        return {
            "review_text": "A useful review",
            "recommendation": "major_revision",
            "strengths": ["Clear objective"],
            "weaknesses": ["Small sample"],
            "publication_recommendations": ["Add a power calculation"],
            "scores": {
                "novelty": 3,
                "methodology": 2,
                "clarity": 4,
                "significance": 3,
                "reproducibility": 2,
            },
        }

    def test_accepts_valid_structured_review(self):
        result = self.valid_result()
        self.assertIs(_validate_result(result), result)

    def test_rejects_unknown_recommendation(self):
        result = self.valid_result()
        result["recommendation"] = "publish_immediately"
        with self.assertRaises(AIProviderError):
            _validate_result(result)

    def test_rejects_score_outside_scale(self):
        result = self.valid_result()
        result["scores"]["novelty"] = 6
        with self.assertRaises(AIProviderError):
            _validate_result(result)


class BuildContentTests(unittest.TestCase):
    def test_figures_pdf_and_link_checks_reach_the_model(self):
        bundle = ManuscriptBundle(
            text="Body [[Таблица 1]]\n| a | b |", file_kind="pdf", file_name="p.pdf", pdf_bytes=b"%PDF-1.4",
            images=[ImageAsset(label="Рисунок 1", mime="image/png", data=b"png", caption="Рисунок 1 — Кривая")],
            references=["1. Ref"], tables_count=1, figures_count=1,
        )
        source = ReviewSource(title="T", keywords=["k1"], bundle=bundle,
                              links=[LinkResult(kind="doi", target="10.1/x", status="not_found")])
        parts = build_responses_content(source, "ru")
        text = parts[0]["text"]
        self.assertIn("| a | b |", text)
        self.assertIn("10.1/x: НЕ НАЙДЕН", text)
        self.assertIn("Ключевые слова: k1", text)
        self.assertEqual([p["type"] for p in parts[1:]], ["input_file", "input_text", "input_image"])
        self.assertTrue(parts[1]["file_data"].startswith("data:application/pdf;base64,"))
        self.assertIn("Кривая", parts[2]["text"])

    def test_abstract_only_is_marked_preliminary(self):
        parts = build_responses_content(ReviewSource(title="T", abstract="A"), "en")
        self.assertIn("предварительный", parts[0]["text"])


if __name__ == "__main__":
    unittest.main()

