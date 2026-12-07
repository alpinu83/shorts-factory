"""shorts-factory 자체 시험 (인터넷·키 없이 실행): python -m unittest discover -s tests -v

1) 위키미디어 배경 사진 관련성 검사: 12/3 실제 오매칭 사례 유형(1904 선교 보고서, 한국전쟁기 중앙청 사진,
   교통방송 사옥)은 걸러지고 주제에 맞는 현재 사진만 고르는지
2) 유튜브 업로드 공개 상태 가드: 승인 표시 없이 public/unlisted가 나가지 않는지
"""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import visuals  # noqa: E402
import youtube_upload  # noqa: E402

PD = "Public domain"


def page(idx, title, cats=(), lic="CC BY 4.0", date="2021-05-03", w=4000, h=2600):
    return {
        "pageid": 1000 + idx,
        "index": idx,
        "title": f"File:{title}",
        "categories": [{"title": f"Category:{c}"} for c in cats],
        "imageinfo": [{
            "mime": "image/jpeg", "width": w, "height": h, "thumbwidth": w, "thumbheight": h,
            "url": f"https://upload.wikimedia.org/x/{idx}.jpg", "thumburl": f"https://upload.wikimedia.org/x/{idx}.jpg",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{idx}",
            "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": "tester"}, "DateTimeOriginal": {"value": date}},
        }],
    }


# 검색 결과 순서는 위키미디어 본문 검색처럼 엉뚱한 자료가 위에 오도록 구성
FIXTURES = {
    "assembly": [
        page(1, "Korea Mission Report 1904 page 12.jpg", ["Korea Mission Field", "1904 in Korea"], PD, "1904"),
        page(2, "General Assembly of the Presbyterian Church scan.png", ["Scanned books"], PD, ""),
        page(3, "Assembly line of a car factory.jpg", ["Automobile factories in Germany"], "CC BY 4.0", "2019"),
        page(4, "National Assembly Proceeding Hall Yeouido Seoul.jpg", ["National Assembly Proceeding Hall", "Yeouido"], "CC BY 2.0", "2019-04-02"),
        page(5, "Korean National Assembly building at night.jpg", ["National Assembly Proceeding Hall"], "CC0", "2022-10-10"),
        page(6, "Commemorative photo of the opening of the 22nd National Assembly of South Korea.jpg", ["22nd National Assembly of South Korea"], "KOGL Type 1", "2024-09-02"),
    ],
    "korean government building": [
        page(1, "Capitol building Seoul Korean War US Army photo.jpg", ["Korean War photographs", "1950s in Seoul"], PD, "1950"),
        page(2, "Government-General Building Keijo.jpg", ["Japanese occupation of Korea", "Government-General Building"], PD, "1930"),
        page(3, "Korean government building 1970s black and white.jpg", ["Black and white photographs of Seoul"], PD, ""),
        page(4, "Government Complex Seoul 2020.jpg", ["Government Complex, Seoul", "Government buildings in South Korea"], "CC BY 4.0", "2020-06-01"),
        page(5, "Sejong Government Complex aerial.jpg", ["Government Complex Sejong", "Buildings completed in 2012"], "KOGL Type 1", "2018-03-10"),
    ],
    "traffic": [
        page(1, "TBS Traffic Broadcasting System headquarters.jpg", ["Traffic Broadcasting System", "Mapo-gu"], "CC BY 4.0", "2016"),
        page(2, "Traffic in New York Times Square.jpg", ["Traffic in New York City"], "CC BY 4.0", "2019"),
        page(3, "Seoul street traffic 1965.jpg", ["1960s in Seoul"], PD, "1965"),
        page(4, "Traffic on Sejong-daero Seoul.jpg", ["Sejong-daero", "Road transport in Seoul"], "CC BY 2.0", "2018-09-01"),
    ],
}

# 원래 쓰던(사람이 보기에) 엉뚱한 사진 번호
BAD = {"assembly": {1, 2, 3, 6}, "korean government building": {1, 2, 3}, "traffic": {1, 2, 3}}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(req, timeout=0):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    q = url.split("gsrsearch=")[1].split("&")[0]
    import urllib.parse
    q = urllib.parse.unquote_plus(q).replace(" filetype:bitmap", "")
    pages = {str(p["pageid"]): p for p in FIXTURES.get(q, [])}
    return FakeResp(json.dumps({"query": {"pages": pages}}).encode())


class CommonsRelevanceTest(unittest.TestCase):
    def setUp(self):
        visuals._cache.clear()

    def run_search(self, q):
        with mock.patch.object(visuals.urllib.request, "urlopen", fake_urlopen):
            return visuals.commons_search(q, "test")

    def test_bad_examples_removed(self):
        for q, bad in BAD.items():
            hits = self.run_search(q)
            ids = {int(h["id"][3:]) - 1000 for h in hits}
            self.assertTrue(hits, f"{q}: 맞는 사진이 하나는 남아야 함")
            self.assertFalse(ids & bad, f"{q}: 엉뚱한 사진이 남음 {ids & bad}")

    def test_pick_is_best_score(self):
        hits = self.run_search("assembly")
        for _ in range(20):
            h = visuals.pick_photo(hits)
            self.assertEqual(h["score"], hits[0]["score"])

    def test_no_match_returns_none(self):
        with mock.patch.object(visuals.urllib.request, "urlopen", fake_urlopen):
            self.assertIsNone(visuals.commons_photo("nothing matches here", set(), "test"))

    def test_relevance_rules(self):
        r = visuals.relevance
        self.assertEqual(r("assembly", "Korea Mission Report 1904.jpg", "")[1] != "", True)
        self.assertEqual(r("Supreme Court of Korea", "Supreme Court of Korea building.jpg", "Supreme Court of Korea", "2017")[1], "")
        self.assertNotEqual(r("Supreme Court of Korea", "Supreme Court of Korea 1975.jpg", "", "")[1], "")  # 옛 연도
        self.assertNotEqual(r("court", "Court in Paris.jpg", "Courts in France", "2019")[1], "")  # 한국 아님
        self.assertNotEqual(r("Gwanghwamun", "Gwanghwamun.jpg", "", "1968:01:01")[1], "")  # 촬영 1968
        # 완공 연도 분류(Buildings completed in 1975)는 옛 사진이 아님
        self.assertEqual(r("National Assembly", "National Assembly Proceeding Hall Seoul.jpg", "Buildings completed in 1975", "2019")[1], "")


class PrivacyGuardTest(unittest.TestCase):
    def test_default_private(self):
        self.assertEqual(youtube_upload.safe_privacy(), "private")
        self.assertEqual(youtube_upload.build_meta("t")["status"]["privacyStatus"], "private")

    def test_public_blocked_without_approval(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(youtube_upload.APPROVAL_ENV, None)
            self.assertEqual(youtube_upload.safe_privacy("public"), "private")
            self.assertEqual(youtube_upload.safe_privacy("unlisted"), "private")
            self.assertEqual(youtube_upload.safe_privacy("public", approved=True), "private")  # 환경 승인 없음
            self.assertEqual(youtube_upload.safe_privacy("PUBLIC "), "private")
            self.assertEqual(youtube_upload.safe_privacy("weird"), "private")

    def test_env_alone_not_enough(self):
        with mock.patch.dict(os.environ, {youtube_upload.APPROVAL_ENV: "yes"}):
            self.assertEqual(youtube_upload.safe_privacy("public"), "private")  # approved 인자 없음
            self.assertEqual(youtube_upload.safe_privacy("public", approved=True), "public")
            self.assertEqual(youtube_upload.safe_privacy("public", approved="yes"), "private")  # True만 인정

    def test_no_publish_at(self):
        meta = youtube_upload.build_meta("t", privacy="public")
        self.assertNotIn("publishAt", meta["status"])
        self.assertEqual(meta["status"]["privacyStatus"], "private")

    def test_make_short_never_passes_approval(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "scripts", "make_short.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("approved=True", src)
        self.assertNotIn('privacy="public"', src)
        self.assertNotIn("SHORTS_PUBLISH_APPROVED", src)


class DescriptionAndPeopleTest(unittest.TestCase):
    """12/5 유튜브 삭제 조치(설명란 기사 링크 = 스팸 정책 위반) 재발 방지 + 연예인 화보 사진 거름"""

    def test_people_filter_catches_celebrity_pictorial(self):
        self.assertTrue(visuals.PEOPLE_RE.search("File:052920_Jang_Won-young_for_Marie_Claire_Korea_02.png"))
        self.assertTrue(visuals.PEOPLE_RE.search("052920 Jang Won-young for Marie Claire Korea 02.png"))
        self.assertTrue(visuals.PEOPLE_CAT_RE.search("Category:K-pop singers | Category:IVE (group)"))
        self.assertFalse(visuals.PEOPLE_RE.search("File:Seoul_City_Hall_Plaza_20180518_184741.jpg"))
        self.assertFalse(visuals.PEOPLE_RE.search("File:Aerial_view_of_Seoul_2.jpg"))

    def test_description_has_no_news_links(self):
        import make_short
        lines = make_short.source_lines([
            "https://www.mt.co.kr/estate/2026/11/16/2026111610570117986",
            "http://www.aptn.co.kr/news/articleView.html?idxno=113281",
            "https://mobile.newsis.com/view/NISX1",
            "https://www.newsis.com/view/NISX2",
            "https://unknown-news.example.kr/a/1",
        ])
        self.assertEqual(lines, "- 머니투데이\n- 아파트관리신문\n- 뉴시스\n- 언론 보도")
        self.assertNotIn("http", lines)
        self.assertNotIn(".", lines)
        job = {"script": {"title": "t", "sources": ["https://www.mt.co.kr/x"], "hashtags": ["#a"]}}
        desc = make_short.describe(job)
        self.assertNotIn("mt.co.kr", desc)
        self.assertIn("머니투데이", desc)


class RetentionEnhancementTest(unittest.TestCase):
    """12/7 쇼츠 완시율 개선: 무음 단축·배경 2.5초 교체·느린 줌·제목 #Shorts 제거·질문 첫 줄"""

    def test_bg_count_splits_every_2_5s_up_to_3_and_keeps_1_for_visual(self):
        import make_short
        self.assertEqual(make_short.bg_count(2.0), 1)
        self.assertEqual(make_short.bg_count(2.5), 1)
        self.assertEqual(make_short.bg_count(2.6), 2)
        self.assertEqual(make_short.bg_count(5.0), 2)
        self.assertEqual(make_short.bg_count(5.1), 3)
        self.assertEqual(make_short.bg_count(12.0), 3)
        self.assertEqual(make_short.bg_count(8.0, visual={"type": "bar"}), 1)

    def test_zoom_filter_alternates_in_and_out(self):
        import make_short
        z_in = make_short.zoom_filter(3.0, zoom_in=True)
        z_out = make_short.zoom_filter(3.0, zoom_in=False)
        self.assertIn("z='1+0.06*", z_in)
        self.assertIn("z='1.06-0.06*", z_out)
        self.assertIn("d=1:s=1080x1920:fps=30", z_in)
        self.assertIn("d=1:s=1080x1920:fps=30", z_out)

    def test_describe_prepends_question_and_keeps_shorts_hashtag(self):
        import make_short
        job = {"script": {"title": "제목", "question": "여러분 생각은 어떠신가요?", "sources": [], "hashtags": ["#경제"]}}
        desc = make_short.describe(job)
        self.assertTrue(desc.startswith("여러분 생각은 어떠신가요?\n\n제목\n"))
        self.assertIn("#Shorts #경제", desc)
        job_no_q = {"script": {"title": "제목만", "sources": [], "hashtags": ["#경제"]}}
        self.assertTrue(make_short.describe(job_no_q).startswith("제목만\n"))

    def test_upload_title_has_no_shorts_suffix(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "scripts", "make_short.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn('{s[\'title\']} #Shorts', src)
        self.assertIn('upload(final, s["title"][:100], describe(job)', src)
        self.assertIn('apad=pad_dur=0.15[a]', src)
        self.assertIn('start_threshold=-45dB', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
