from applyapp.nodes import settle_critique


def test_length_docks_the_score_and_does_not_fail():
    settled = settle_critique(
        {
            "score": 9,
            "resume_failures": ["Resume: the draft runs past two pages."],
            "cover_failures": [],
        },
        cut_notes=["Partner Success Manager — Apr 2025 – Present: dropped 1 extra bullets to keep 5."],
    )
    assert settled["resume_pass"] is True
    assert settled["cover_letter_pass"] is True
    assert settled["score"] == 8
    assert settled["resume_failures"] == []
    assert settled["practice_notes"]


def test_formatting_fixes_together_cost_one_point():
    settled = settle_critique(
        {"score": 10, "resume_failures": [], "cover_failures": []},
        cut_notes=["Partner Success Manager — Apr 2025 – Present: dropped 1 extra bullets to keep 5."],
        title_note='Added the posting title "Editor" to the cover letter.',
        style_notes=['Name the posting title exactly as "Editor". Do not add seniority.'],
    )
    assert settled["resume_pass"] is True
    assert settled["cover_letter_pass"] is True
    assert settled["score"] == 9


def test_a_missing_title_is_inserted_as_a_score_note():
    settled = settle_critique(
        {"score": 8, "resume_failures": [], "cover_failures": []},
        title_note='Added the posting title "Editor" to the cover letter.',
    )
    assert settled["cover_letter_pass"] is True
    assert settled["score"] == 7
    assert "Editor" in settled["practice_notes"][0]


def test_an_unsupported_fact_fails_and_caps_the_score():
    settled = settle_critique(
        {
            "score": 9,
            "resume_failures": ["Resume: invented a 40% lift that is not in the accomplishments."],
            "cover_failures": [],
        }
    )
    assert settled["resume_pass"] is False
    assert settled["score"] == 4
    assert settled["resume_feedback"].startswith("Resume:")


def test_a_score_outside_one_to_ten_falls_back():
    settled = settle_critique({"score": 40, "resume_failures": [], "cover_failures": []})
    assert settled["score"] == 5
    failed = settle_critique({"score": "high", "resume_failures": ["Cover letter was filed on the resume by mistake."]})
    assert failed["score"] == 3
