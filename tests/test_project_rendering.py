"""Exports preserve the finalized project selection, including an empty one."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from smartapply.cv import CvDocxRenderer, HtmlApplicationRenderer
from smartapply.llm import AdaptedCV
from smartapply.profile import Project, get_profile


@pytest.fixture(
    params=[
        [],
        ["proj_ner_camembert"],
        ["proj_smartapply", "proj_evidence_rag"],
        ["proj_geometry", "proj_smartapply", "proj_evidence_rag", "proj_gpt2"],
        ["unknown_project"],
    ],
    ids=["empty", "single", "preserve-order", "four-projects", "unknown-without-fallback"],
)
def adapted(request) -> AdaptedCV:
    return AdaptedCV(
        cv_title="Data Scientist",
        professional_summary="Python, NLP and RAG experience.",
        selected_experiences=[],
        selected_project_ids=request.param,
        skills_order=[],
        warnings=[],
    )


def test_html_preserves_final_project_selection(adapted: AdaptedCV) -> None:
    profile = get_profile()
    by_id = {project.id: project for project in profile.projects}
    expected = [by_id[pid] for pid in adapted.selected_project_ids if pid in by_id]

    html = HtmlApplicationRenderer(profile).render_cv_html(adapted)
    document = BeautifulSoup(html, "html.parser")

    assert [row.get_text(strip=True) for row in document.select(".project-row strong")] == [
        project.name for project in expected
    ]
    assert bool(document.select_one("section.projects")) == bool(expected)


def test_docx_preserves_final_project_selection(adapted: AdaptedCV) -> None:
    profile = get_profile()
    by_id = {project.id: project for project in profile.projects}
    expected = [by_id[pid] for pid in adapted.selected_project_ids if pid in by_id]

    document = CvDocxRenderer(profile).render(adapted)
    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    project_lines = [text for text in paragraphs if text.startswith("• ")]

    assert project_lines == [
        f"• {project.name}{' ↗' if project.url else ''}  {project.description}"
        for project in expected
    ]
    if not adapted.selected_project_ids:
        assert "Projects" not in paragraphs


def test_project_exports_keep_the_repository_and_demo_links() -> None:
    repository_url = "https://example.com/repository"
    demo_url = "https://example.com/demo"
    project = Project.model_validate({
        "id": "project_demo",
        "name": "Project with a demo",
        "url": repository_url,
        "demo_url": demo_url,
        "bullets": [{"id": "project_body", "text": "Project description."}],
    })
    profile = get_profile().model_copy(update={"projects": [project]})
    adapted = AdaptedCV(
        cv_title="Data Scientist",
        professional_summary="Python and NLP experience.",
        selected_experiences=[],
        selected_project_ids=[project.id],
        skills_order=[],
        warnings=[],
    )

    html = HtmlApplicationRenderer(profile).render_cv_html(adapted)
    row = BeautifulSoup(html, "html.parser").select_one(".project-row")
    assert row is not None
    assert [(a.get_text(), a["href"]) for a in row.select("a")] == [
        (project.name, repository_url),
        ("View the demo", demo_url),
    ]

    document = CvDocxRenderer(profile).render(adapted)
    paragraph = next(p for p in document.paragraphs if p.text.startswith(f"• {project.name}"))
    assert [(link.text, link.url) for link in paragraph.hyperlinks] == [
        (f"{project.name} ↗", repository_url),
        ("View the demo ↗", demo_url),
    ]
