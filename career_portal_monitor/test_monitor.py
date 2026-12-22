import unittest
from datetime import date, timedelta

from monitor import Job, extract_jobs, fetch_oracle, fetch_workday, matches, mentioned_experience_ranges


FILTERS = {
    "locations": ["mumbai", "pune"],
    "excluded_locations": ["thane", "navi mumbai", "airoli"],
    "role_keywords": ["data analyst", "research analyst", "business analyst"],
    "skill_keywords": ["sql", "python", "excel", "data"],
    "reject_title_keywords": ["senior", "lead", "manager"],
    "reject_employment_keywords": ["internship"],
    "max_experience_years": 2,
    "allow_unspecified_experience": True,
}


class MonitorTests(unittest.TestCase):
    def test_experience_parser(self):
        self.assertEqual(mentioned_experience_ranges("Experience: 0-2 years"), [(0, 2)])
        self.assertEqual(mentioned_experience_ranges("minimum 3 years"), [(3, 3)])

    def test_good_match(self):
        job = Job("Acme", "Junior Data Analyst", "Pune", "https://x/jobs/1", "SQL and Python. 0-2 years.", str(date.today()))
        self.assertTrue(matches(job, FILTERS)[0])

    def test_excluded_location(self):
        job = Job("Acme", "Data Analyst", "Navi Mumbai", "https://x/jobs/2", "SQL data role.", str(date.today()))
        self.assertFalse(matches(job, FILTERS)[0])

    def test_senior_rejected(self):
        job = Job("Acme", "Senior Data Analyst", "Mumbai", "https://x/jobs/3", "SQL data role.", str(date.today()))
        self.assertFalse(matches(job, FILTERS)[0])

    def test_internship_rejected(self):
        job = Job("Acme", "Data Analyst Intern", "Mumbai", "https://x/jobs/4", "SQL data internship.", str(date.today()))
        self.assertFalse(matches(job, FILTERS)[0])

    def test_html_extraction(self):
        page = '<div><a href="/jobs/123">Junior Data Analyst</a><p>Pune · SQL · 0-2 years</p></div>'
        jobs = extract_jobs("Acme", "https://example.com/careers", page, "2026-12-16")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].url, "https://example.com/jobs/123")

    def test_short_listing_keeps_its_location(self):
        page = ('<html><body><main><section><div><div><a href="/jobs/123">Junior Data Analyst</a>'
                '<p>Pune · SQL · 0-2 years</p></div></div></section></main></body></html>')
        job = extract_jobs("Acme", "https://example.com/careers", page, "2026-12-16")[0]
        self.assertEqual(job.location, "Pune")
        self.assertTrue(matches(job, FILTERS)[0])

    def test_neighbour_location_is_not_borrowed(self):
        page = ('<ul><li><a href="/jobs/1">Data Analyst</a><p>Pune · SQL · 0-2 years</p></li>'
                '<li><a href="/jobs/2">Data Analyst II</a><p>Navi Mumbai · SQL · 5+ years</p></li></ul>')
        jobs = {j.url[-1]: j for j in extract_jobs("Acme", "https://x.com", page, "2026-12-16")}
        self.assertTrue(matches(jobs["1"], FILTERS)[0])
        self.assertFalse(matches(jobs["2"], FILTERS)[0])
        self.assertEqual(jobs["2"].location, "Navi Mumbai")

    def test_several_links_for_one_job(self):
        # card layout as on careers.spglobal.com
        card = ('<li><div><h3><a href="/jobs/{0}?lang=en-us">{1}</a></h3><p>{2}</p><p>SQL</p>'
                '<a href="https://x.wd5.myworkdayjobs.com/job/{0}/apply" aria-label="Apply Now : {1}">Apply</a>'
                '<a href="/jobs/{0}?lang=en-us" aria-label="Read More about {1} {0}">Read More</a></div></li>')
        page = "<html><body><main><ul>" + card.format(332890, "Data Analyst", "Mumbai, India") + card.format(332891, "Research Analyst", "Thane, India") + "</ul></main></body></html>"
        jobs = extract_jobs("S", "https://x.com/jobs", page, "2026-12-16")
        self.assertEqual([(j.title, j.location) for j in jobs], [("Data Analyst", "Mumbai"), ("Research Analyst", "Thane")])

    def test_location_from_the_link(self):
        page = '<html><body><ul><li><a href="/job/IN-MH-Navi-Mumbai/Data-Analyst_1">Data Analyst</a></li><li><a href="/job/pune/Data-Analyst_2">Data Analyst</a></li></ul></body></html>'
        self.assertEqual([j.location.lower() for j in extract_jobs("S", "https://x.com/", page, "2026-12-16")], ["navi mumbai", "pune"])

    def test_oracle_feed(self):
        # shape copied from Kotak Mahindra Bank's live feed, 16 Dec 2026
        fresh = date.today().isoformat()
        old = (date.today() - timedelta(days=45)).isoformat()
        rows = [
            {"Id": "1", "Title": "Data Analyst_SUPPORT_0755_1288", "PostedDate": fresh, "ShortDescriptionStr": "",
             "PrimaryLocation": "Mumbai, Maharashtra, India", "secondaryLocations": []},
            {"Id": "2", "Title": "Data Analyst_X_1", "PostedDate": old, "ShortDescriptionStr": "",
             "PrimaryLocation": "Mumbai, Maharashtra, India", "secondaryLocations": []},
        ]
        url = "https://hcbt.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/jobs"
        jobs = {j.url.rsplit("/", 1)[1]: j for j in fetch_oracle("Kotak", url, fresh, lambda u: {"items": [{"requisitionList": rows}]})}
        self.assertEqual(jobs["1"].title, "Data Analyst")
        self.assertTrue(matches(jobs["1"], FILTERS)[0])
        self.assertFalse(matches(jobs["2"], FILTERS)[0])

    def test_oracle_asks_for_india_when_the_list_is_worldwide(self):
        # numbers and ids as on JPMorganChase's live feed, 16 Dec 2026
        calls = []

        def fetch(url):
            calls.append(url)
            india = "selectedLocationsFacet=300000000289360" in url
            row = {"Id": "7" if india else "8", "Title": "Data Analyst", "PostedDate": "", "PrimaryLocation": "Mumbai, Maharashtra, India" if india else "Plano, TX"}
            return {"items": [{"TotalJobsCount": 1 if india else 877, "requisitionList": [row],
                               "locationsFacet": [{"Id": 300000000289360, "Name": "India"}]}]}

        jobs = fetch_oracle("JPMC", "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs", "2026-12-16", fetch)
        self.assertEqual([j.url[-5:] for j in jobs], ["job/7"])

    def test_workday_feed(self):
        bodies = []

        def send(url, body):
            self.assertEqual(url, "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs")
            self.assertLessEqual(body["limit"], 20)
            bodies.append(body)
            facets = [{"facetParameter": "locationMainGroup", "values": [
                {"facetParameter": "locationCountry", "descriptor": "Country", "values": [{"descriptor": "India", "id": "in"}]},
                {"facetParameter": "locations", "descriptor": "Location", "values": [{"descriptor": "Mumbai", "id": "mu"}, {"descriptor": "Pune", "id": "pu"}, {"descriptor": "London", "id": "lo"}]}]}]
            rows = [{"title": f"Data Analyst {i}", "externalPath": f"/job/Mumbai/DA_{i}", "locationsText": "Mumbai", "postedOn": "Posted Today", "bulletFields": ["R1"]} for i in range(22)]
            rows += [{"title": "Data Analyst Old", "externalPath": "/job/x/old", "locationsText": "Pune", "postedOn": "Posted 30+ Days Ago"},
                     {"title": "Data Analyst Multi", "externalPath": "/job/x/multi", "locationsText": "2 Locations", "postedOn": "Posted Yesterday"}]
            return {"facets": facets, "jobPostings": rows[body["offset"]:body["offset"] + 20]}

        detail = {"jobPostingInfo": {"location": "London", "additionalLocations": ["Pune"], "jobDescription": "<p>SQL, 5+ years</p>"}}
        jobs = fetch_workday("Acme", "https://acme.wd1.myworkdayjobs.com/en-US/Careers", date.today().isoformat(), ["mumbai", "pune"], send, lambda u: detail)
        self.assertEqual(bodies[1]["appliedFacets"], {"locations": ["mu", "pu"]})
        self.assertEqual(len(jobs), 24)
        by = {j.title: j for j in jobs}
        self.assertTrue(matches(by["Data Analyst 21"], FILTERS)[0])
        self.assertEqual(matches(by["Data Analyst Old"], FILTERS)[1], ["posted 31 days ago"])
        self.assertEqual(by["Data Analyst Multi"].location, "London; Pune")
        self.assertEqual(matches(by["Data Analyst Multi"], FILTERS)[1], ["experience above 2 years"])


if __name__ == "__main__":
    unittest.main()

