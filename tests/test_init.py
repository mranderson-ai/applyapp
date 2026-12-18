from applyapp.seeds import ROLE_ATS, ROLE_DESIGN, build_library, classify
from applyapp.setup_home import (
    AGENT_PROJECT_DOCS,
    EXAMPLE_SEEDS,
    ensure_configured,
    init_home,
    interview,
    needs_interview,
    with_bundled_guidance,
)


def test_init_creates_a_local_home_without_touching_an_existing_env(tmp_path):
    existing = tmp_path / "project.env"
    existing.write_text("ANTHROPIC_API_KEY=keep-me\n", encoding="utf-8")
    notes = init_home(tmp_path / "home", env_file=existing)
    assert (tmp_path / "home" / "Agent Project Docs" / "Job Roles" / "jobs.xlsx").is_file()
    assert not (tmp_path / "home" / "jobs.xlsx").exists()
    assert (tmp_path / "home" / "output").is_dir()
    assert (tmp_path / "home" / "seeds" / "Human Writings.md").is_file()
    assert (tmp_path / "home" / "seeds" / "Career_Accomplishments_OPTIMIZED.md").is_file()
    docs = tmp_path / "home" / "Agent Project Docs"
    assert (docs / "ApplyApp Document Design.md").is_file()
    assert (docs / "Resume & Cover Letter Optimization Paper.md").is_file()
    assert (docs / "Job Roles" / "jobs.xlsx").is_file()
    assert "keep-me" in existing.read_text(encoding="utf-8")
    assert any("left existing file" in line for line in notes)


def test_init_writes_env_when_missing_and_example_names_classify(tmp_path):
    env_file = tmp_path / ".env"
    init_home(tmp_path / "home", env_file=env_file)
    text = env_file.read_text(encoding="utf-8")
    assert "JOB_QUEUE=local" in text
    assert "DOCUMENT_STORE=local" in text
    assert "ANTHROPIC_API_KEY=" in text
    assert "Job Roles/jobs.xlsx" in text
    assert (env_file.stat().st_mode & 0o777) == 0o600
    seed_roles = {
        classify(path.name, list(path.relative_to(EXAMPLE_SEEDS).parent.parts))
        for path in EXAMPLE_SEEDS.rglob("*")
        if path.is_file()
    }
    assert {"accomplishments", "human_writings", "prior_resume"} <= seed_roles
    doc_roles = {
        classify(path.name, list(path.relative_to(AGENT_PROJECT_DOCS).parent.parts))
        for path in AGENT_PROJECT_DOCS.rglob("*")
        if path.is_file()
    }
    assert {"ats_guidance", "document_design"} <= doc_roles
    assert "accomplishments" not in doc_roles


def test_first_run_asks_for_folders_and_models(tmp_path):
    env_file = tmp_path / ".env"
    answers = iter(
        [
            "",
            "",
            "",
            "",
            "",
            "y",
            "claude-sonnet-5",
            "example-anthropic-key",
            "llama3.1",
        ]
    )
    notes = interview(env_file, input_func=lambda _prompt: next(answers), home=tmp_path / "home")
    text = env_file.read_text(encoding="utf-8")
    assert "JOB_QUEUE=local" in text
    assert "LOCAL_SEED_DIR=" in text
    assert "LOCAL_AGENT_DOCS_DIR=" in text
    assert "Job Roles" in text
    assert "ANTHROPIC_API_KEY=example-anthropic-key" in text
    assert "CRITIQUE_MODEL=llama3.1" in text
    assert (tmp_path / "home" / "seeds" / "Human Writings.md").is_file()
    assert (tmp_path / "home" / "seeds" / "Career_Accomplishments_OPTIMIZED.md").is_file()
    assert any("Job Roles:" in line for line in notes)
    assert needs_interview(env_file) is False


def test_a_filled_in_env_skips_the_questions(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ANTHROPIC_API_KEY=example-anthropic-key\nGOOGLE_SHEET_ID=sheet\nGOOGLE_SEED_FOLDER_ID=folder\n",
        encoding="utf-8",
    )
    assert needs_interview(env_file) is False
    assert ensure_configured(env_file, stdin_is_tty=False) is True


def test_shipped_guidance_papers_are_the_full_originals():
    optimization = (AGENT_PROJECT_DOCS / "Resume & Cover Letter Optimization Paper.md").read_text(encoding="utf-8")
    design = (AGENT_PROJECT_DOCS / "ApplyApp Document Design.md").read_text(encoding="utf-8")
    assert optimization.startswith("# Algorithmic Resume Optimization")
    assert "Counter-Detection Engineering Guidelines" in optimization
    assert "Strategic Keyword Vectors and Semantic Taxonomy Mapping" in optimization
    assert "Recruiter Screen: Outcome, Ownership, and Influence" in optimization
    assert "Show the so what" in optimization
    assert "problems the candidate spotted" in optimization
    assert "Prove influence without a title" in optimization
    assert "Examples are shapes, not facts." in optimization
    assert "Replace this with your own rules" not in optimization
    assert design.startswith("# Visual Design & Typographic Specification")
    assert "ATS-Safe Rendering Rules" in design
    assert "Example pointer" not in design
    assert classify("Resume & Cover Letter Optimization Paper.md", []) == "ats_guidance"
    assert classify("ApplyApp Document Design.md", []) == "document_design"
    assert classify("Career_Accomplishments_OPTIMIZED.md", []) == "accomplishments"
    assert classify("Cover Letter - Northwind.md", []) == "prior_resume"


def test_missing_guidance_papers_fall_back_to_the_shipped_originals():
    files = with_bundled_guidance(
        [{"name": "Career_Accomplishments_OPTIMIZED.md", "parents": [], "text": "One role."}]
    )
    library = build_library(files, max_chars=200_000)
    assert library.has(ROLE_ATS)
    assert library.has(ROLE_DESIGN)
    assert "Algorithmic Resume Optimization" in library.by_role(ROLE_ATS)[0].text
    assert "Visual Design & Typographic Specification" in library.by_role(ROLE_DESIGN)[0].text


def test_an_edited_guidance_file_is_not_replaced():
    files = with_bundled_guidance(
        [{"name": "ApplyApp Document Design.md", "parents": [], "text": "Custom margins."}]
    )
    design = [file for file in files if "document design" in file["name"].lower()]
    assert design == [{"name": "ApplyApp Document Design.md", "parents": [], "text": "Custom margins."}]


def test_unattended_run_does_not_prompt_when_unset(tmp_path):
    missing = tmp_path / ".env"
    assert needs_interview(missing) is True
    assert ensure_configured(missing, stdin_is_tty=False) is False
