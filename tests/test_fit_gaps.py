from applyapp.llm import ANALYZE_SYSTEM
from applyapp.models import JobAnalysis, rehome_match_gaps
from applyapp.review import _fit


def test_meeting_or_exceeding_a_requirement_is_not_a_gap():
    years = (
        "The posting asks for 3-4+ years in SE. Candidate has 5+ years as SE "
        "(May 2020–June 2025). This is a match."
    )
    deals = (
        "The posting asks for Enterprise deals ($200k-$500k). "
        "Candidate closed Fortune 100 deals including a $2M ARR deal and combined >$4M. "
        "This exceeds the requirement but is a valid match."
    )
    analysis = rehome_match_gaps(
        {
            "overlap_with_seeds": ["Python services"],
            "gaps_do_not_fabricate": [years, deals, "Kubernetes"],
        }
    )
    assert analysis["gaps_do_not_fabricate"] == ["Kubernetes"]
    assert analysis["overlap_with_seeds"] == ["Python services", years, deals]


def test_a_stated_miss_stays_a_gap():
    miss = "The posting asks for a public-company audit. This is not a match. Do not fabricate it."
    analysis = rehome_match_gaps({"gaps_do_not_fabricate": [miss, "Kubernetes"]})
    assert analysis["gaps_do_not_fabricate"] == [miss, "Kubernetes"]


def test_the_review_page_shows_a_saved_match_as_overlap():
    fit = _fit(
        {
            "analysis": {
                "overlap_with_seeds": [],
                "gaps_do_not_fabricate": [
                    "The posting asks for demo building. Candidate owned POCs. This is a match.",
                    "Kubernetes",
                ],
            }
        }
    )
    assert fit["gaps"] == ["Kubernetes"]
    assert fit["overlap"] == ["The posting asks for demo building. Candidate owned POCs. This is a match."]


def test_analyze_instructions_keep_a_match_out_of_the_gap_list():
    assert "A match is never a gap" in ANALYZE_SYSTEM
    assert "more than it asks" in ANALYZE_SYSTEM
    schema = JobAnalysis.model_json_schema()
    gaps = schema["properties"]["gaps_do_not_fabricate"]["description"]
    overlap = schema["properties"]["overlap_with_seeds"]["description"]
    assert "Never put a met or exceeded requirement here" in gaps
    assert "not a gap" in overlap
