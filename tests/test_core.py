"""核心功能与合规边界自动化单元测试。"""
import unittest
from app.database import _is_safe_job, load_all_jobs
from app.server import app
from crawler.taxonomy import (
    ORG_TYPES,
    expand_query_with_glossary,
    infer_org_type,
    is_privacy_sensitive_notice,
    is_unrelated_discipline,
)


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
        self.assertIn("教育部24365就业平台", meta["sources"])
        self.assertIn("org_types", meta)
        for ot in ORG_TYPES:
            self.assertGreater(meta["org_types"].get(ot, 0), 0, f"应包含 {ot} 真实在招岗位")

    def test_org_type_precision_and_expiry_guard(self):
        # 反标题党：私企不得误归为公务员
        self.assertEqual(
            infer_org_type("小船出海教育科技(北京)有限公司", "公务员一般的岗！本科免笔试！", "民营企业"),
            "私企/民企",
        )
        # 事业单位优先于“教育局”机关字样
        self.assertEqual(
            infer_org_type("厦门市教育局", "面向2027届高校毕业生招聘事业单位教师", "机关/事业单位"),
            "事业单位/科研院所",
        )
        self.assertEqual(
            infer_org_type("广东省", "广东省2027年度选调优秀大学毕业生公告", "机关"),
            "公务员/选调生",
        )
        self.assertEqual(
            infer_org_type("内蒙古交通集团有限公司", "2026年下半年公开招聘"),
            "央国企",
        )
        self.assertTrue(is_unrelated_discipline("广州市卫生健康系统事业单位 - 全科医师/中医/儿科/护理"))
        # 过期截止日期岗位应在读路径实时拦截
        self.assertFalse(
            _is_safe_job({"company": "测试单位", "job_title": "机械工程师", "deadline": "2020-01-01"})
        )
        self.assertTrue(
            _is_safe_job({"company": "测试单位", "job_title": "机械工程师", "deadline": "2099-12-31"})
        )

    def test_jobs_org_type_filter(self):
        r = self.client.get("/api/jobs?org_type=公务员/选调生&page_size=10")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertGreater(data["total"], 0)
        for item in data["items"]:
            self.assertEqual(item.get("org_type"), "公务员/选调生")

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
