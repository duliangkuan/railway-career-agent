"""核心功能与合规边界自动化单元测试。"""
import unittest
from app.database import load_all_jobs
from app.server import app
from crawler.taxonomy import is_privacy_sensitive_notice, expand_query_with_glossary


class RailwayCareerAgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.test_client()
        cls.jobs = load_all_jobs()

    def test_dataset_populated(self):
        self.assertGreater(len(self.jobs), 100, "应至少采集到 100 条以上真实铁路行业岗位")

    def test_privacy_filter(self):
        self.assertTrue(is_privacy_sensitive_notice("中国铁路北京局2027年拟录用人员公示"))
        self.assertTrue(is_privacy_sensitive_notice("某铁路局面试名单公示"))
        self.assertFalse(is_privacy_sensitive_notice("中国铁路北京局集团有限公司2027年度招聘高校毕业生公告（一）"))

    def test_glossary_expansion(self):
        expanded = expand_query_with_glossary("动车组机械师")
        self.assertIn("动车组机械师", expanded)

    def test_health_and_meta(self):
        r1 = self.client.get("/api/health")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.get_json()["ok"])

        r2 = self.client.get("/api/meta")
        self.assertEqual(r2.status_code, 200)
        meta = r2.get_json()
        self.assertGreater(meta["total_jobs"], 100)
        self.assertIn("中国铁路人才招聘网", meta["sources"])
        self.assertIn("国聘网", meta["sources"])

    def test_jobs_search_and_filter(self):
        r = self.client.get("/api/jobs?q=车辆工程&page_size=10")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertGreater(data["total"], 0)
        self.assertLessEqual(len(data["items"]), 10)

    def test_rule_recommend(self):
        r = self.client.post(
            "/api/recommend",
            json={
                "profile": {
                    "major": "车辆工程",
                    "education": "本科",
                    "english": "四级",
                    "target_region": "华北",
                    "accept_shift": True,
                    "accept_outdoor": True,
                },
                "use_ai": False,
                "top_k": 5,
            },
        )
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(len(data["recommendations"]), 5)
        self.assertGreaterEqual(data["recommendations"][0]["score"], 60)

    def test_chat_rule_fallback_without_code(self):
        r = self.client.post("/api/chat", json={"question": "动车组机械师是做什么的？", "use_ai": False})
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertIn("动车组", data["answer"])
        self.assertEqual(data["ai_mode"], "rule_only")


if __name__ == "__main__":
    unittest.main()
