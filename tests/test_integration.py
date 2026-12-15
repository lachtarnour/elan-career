"""End-to-end integration test on a realistic sample of jobs.

Drives the entire pipeline with mocked LLM — no API keys, no network.
Verifies anti-hallucination, persistence, and artifact files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from smartapply.llm import (
    ApplicationTexts,
    CVSelection,
    DocumentTextReview,
    MockLLMProvider,
    OfferExtractionOutput,
)
from smartapply.profile import get_profile
from tests.fit_fixtures import evaluation_from_user


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "smartapply.db"
    output_dir = tmp_path / "output"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("OUTPUT_DIR", str(output_dir))

    from smartapply.config import get_settings

    get_settings.cache_clear()
    from smartapply.database.session import reset_engine_cache

    reset_engine_cache()
    from smartapply.database.session import init_db

    init_db()
    yield


SAMPLE_JOBS = [
    {
        "title": "Data Scientist NLP",
        "company": "Example Health",
        "location": "Paris, France",
        "contract_type": "CDI",
        "remote_policy": "hybrid",
        "application_url": "https://health.example.com/jobs/42",
        "description": (
            "Vos missions\n"
            "Concevoir des pipelines RAG (BM25, FAISS, reranking) sur des données "
            "médicales. Fine-tuner des modèles Hugging Face. Déployer en production "
            "via Docker et AWS. Travailler avec PyTorch et Whisper pour la voix.\n\n"
            "Profil recherché\n"
            "2-4 ans d'expérience en ML. Maîtrise Python, PyTorch. NLP solide. "
            "Connaissance des outils LLM (Hugging Face, LangChain). Anglais courant."
        ),
    },
    {
        "title": "Senior ML Engineer",
        "company": "Example Model Lab",
        "location": "Paris, France",
        "contract_type": "CDI",
        "remote_policy": "onsite",
        "application_url": "https://models.example.com/ml-engineer",
        "description": (
            "Build distributed training infrastructure for foundation models. "
            "5+ years of experience required. PyTorch, JAX, CUDA expert. "
            "PhD preferred."
        ),
    },
    {
        "title": "Data Analyst BI",
        "company": "Example Retail",
        "location": "Massy, France",
        "contract_type": "CDI",
        "remote_policy": "hybrid",
        "application_url": "https://retail.example.com/analyst",
        "description": (
            "Création de dashboards Power BI. Reporting financier mensuel. "
            "SQL avancé requis. Pas de développement Python."
        ),
    },
    {
        "title": "Sales Director Europe",
        "company": "Example Sales",
        "location": "Paris, France",
        "contract_type": "CDI",
        "remote_policy": "hybrid",
        "application_url": "https://sales.example.com/careers",
        "description": (
            "Lead the European B2B sales organization. 10+ years of experience "
            "managing enterprise sales teams. Hit aggressive growth targets."
        ),
    },
    {
        "title": "AI Research Engineer",
        "company": "Example Research",
        "location": "Remote (EU)",
        "contract_type": "CDI",
        "remote_policy": "remote",
        "application_url": "https://research.example.com/jobs/ai-researcher",
        "description": (
            "Research engineer to push the state of the art in multimodal AI. "
            "Strong publications and engineering skills. PyTorch, Transformers, "
            "Diffusion models. 2-5 years experience."
        ),
    },
]


def _register_llm_fixtures() -> None:
    MockLLMProvider.clear()
    MockLLMProvider.register(
        "job_offer_extraction",
        OfferExtractionOutput(
            role_type="Data Scientist NLP",
            seniority="mid",
            offer_language="fr",
            domain="HealthTech",
            main_tasks=[
                "Concevoir des pipelines RAG",
                "Fine-tuner des modèles transformers",
                "Déployer en production",
            ],
            required_skills=["Python", "PyTorch", "RAG", "FAISS"],
            nice_to_have=["AWS", "Docker"],
            cv_keywords_to_include=[
                "PyTorch",
                "Hugging Face",
                "FAISS",
                "BM25",
                "Whisper",
                "RAG",
            ],
        ),
    )
    MockLLMProvider.register(
        "job_fit_assessment",
        lambda **kwargs: evaluation_from_user(kwargs["user"], score=0.75),
    )
    MockLLMProvider.register(
        "cv_adaptation",
        CVSelection(
            cv_title="Data Scientist – NLP & Multimodal AI",
            selected_certificate_ids=[],
            selected_project_ids=[
                "proj_evidence_rag",
                "proj_ner_camembert",
                "proj_gpt2",
            ],
            project_selection_reasons=[
                {
                    "project_id": project_id,
                    "reason": "Demonstrates documented NLP model and pipeline work.",
                    "offer_evidence": "Fine-tuner des modèles transformers",
                    "complementary_value": "",
                }
                for project_id in ["proj_evidence_rag", "proj_ner_camembert", "proj_gpt2"]
            ],
            skills_order=["ml_ai", "data_infra", "stats_signal"],
            warnings=[],
        ),
    )
    MockLLMProvider.register(
        "application_texts",
        ApplicationTexts(
            professional_summary=(
                "Data Scientist with 2 years in NLP and machine learning. "
                "Built RAG and speech pipelines and evaluated multimodal "
                "classifiers with 0.82 accuracy on synthetic test samples."
            ),
            motivation_letter_subject="Candidature - Data Scientist NLP - Camille Martin",
            motivation_letter_body=(
                "Diplômé du master en data science d'Example University, je dispose de près "
                "de trois ans d'expérience au total, stages compris. Je vous adresse ma "
                "candidature pour le poste de Data Scientist NLP.\n\n"
                "Les missions de recherche documentaire et de traitement du langage "
                "présentées dans votre offre m'intéressent par leur lien avec des "
                "besoins concrets. Je souhaite contribuer à des systèmes dont les "
                "réponses sont utiles et compréhensibles. Le travail sur les données "
                "médicales demande une attention particulière à la qualité des sources "
                "et à la manière de présenter les résultats aux utilisateurs.\n\n"
                "Mes deux années chez Aurore Labs m'ont permis de construire des pipelines "
                "NLP avec Whisper et PyTorch, ainsi que des classifieurs multimodaux "
                "atteignant une exactitude de 0.82 sur un jeu de test synthétique. "
                "Le projet Evidence RAG, fondé sur BM25, FAISS, reranking et "
                "génération de réponses sourcées, rejoint directement les missions de "
                "RAG, de fine-tuning et de déploiement que vous décrivez. Ce parcours "
                "combine expérimentation, évaluation et intégration logicielle sur des "
                "données complexes.\n\n"
                "Je souhaite poursuivre ce travail dans une équipe où les choix "
                "techniques se discutent à partir des usages et des résultats observés. "
                "Je pourrais contribuer aux expérimentations, à leur évaluation et à "
                "la documentation des limites rencontrées. Je serais ravi d'échanger "
                "sur vos priorités et sur la manière dont mon parcours pourrait "
                "soutenir vos sujets NLP et IA appliquée."
            ),
        ),
    )
    MockLLMProvider.register(
        "document_review",
        DocumentTextReview(
            issues=[],
        ),
    )


def test_full_pipeline_on_realistic_sample(tmp_path: Path) -> None:
    """Ingest 5 jobs → process → apply to top 2. Verify everything."""
    _register_llm_fixtures()

    from sqlalchemy import select

    from smartapply.database import session_scope
    from smartapply.database.models import Job, JobAnalysis
    from smartapply.offers import RawJob
    from smartapply.pipeline import Pipeline
    from smartapply.pipeline.ingestor import Ingestor

    p = Pipeline(llm=MockLLMProvider())

    # Mock fetched results: a user-entered offer deliberately bypasses filters.
    Ingestor()._persist("fixture_search", [RawJob(
        external_id=f"fixture_search:{index}", source="fixture_search", **job_data,
    ) for index, job_data in enumerate(SAMPLE_JOBS)])

    # ---- Step 2: Process ----
    process_report = p.process_pending()
    assert process_report.total == 5
    # Sales Director should be filtered out by the rules engine.
    # Data Scientist NLP + AI Research Engineer must be analyzed.
    assert process_report.kept_after_filter >= 2
    assert process_report.kept_after_filter <= 4
    assert process_report.analyzed >= 2

    # ---- Step 3: Select completed analyses by AI fit ----
    with session_scope() as s:
        top = list(s.scalars(
            select(Job).join(JobAnalysis).where(
                Job.archived_at.is_(None), Job.analyzed_at.is_not(None),
                JobAnalysis.fit_score.is_not(None),
            ).order_by(JobAnalysis.fit_score.desc(), Job.id.asc()).limit(2)
        ))
        top_ids = [j.id for j in top]
        top_companies = [j.source_company for j in top]

    assert top_ids
    # The Sales Director should NOT be in the top
    assert "Example Sales" not in top_companies
    with session_scope() as s:
        assert [s.get(Job, job_id).analysis.fit_score for job_id in top_ids] == sorted(
            [s.get(Job, job_id).analysis.fit_score for job_id in top_ids], reverse=True
        )

    reports = []
    for jid in top_ids:
        report = p.apply_to(jid)
        reports.append(report)
        assert report.application_id is not None
        assert report.docx_path and Path(report.docx_path).exists()
        assert report.cv_pdf_path and Path(report.cv_pdf_path).exists()
        assert report.letter_pdf_path and Path(report.letter_pdf_path).exists()
        assert Path(report.docx_path).parent.name == str(report.application_id)
        # Anti-hallucination: no validation errors after auto-fix
        assert not report.validation_errors
        assert report.document_review

    # ---- Step 4: Verify generated CV contains the fixture's profile facts ----
    from docx import Document

    docx_path = reports[0].docx_path
    doc = Document(docx_path)
    text = "\n".join(p.text for p in doc.paragraphs)
    # Extract text from tables too
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                text += "\n" + cell.text

    # Fixture facts from the profile must appear
    assert "Camille Martin" in text
    assert "Aurore Labs" in text
    assert "0.82" in text  # the synthetic fixture metric
    assert "Whisper" in text  # real tech from profile
    # Allowed skills should appear
    assert "PyTorch" in text

    # ---- Step 5: Application persisted with its complete document dossier ----
    from smartapply.database.models import Application

    with session_scope() as s:
        app = s.get(Application, reports[0].application_id)
        assert app is not None
        assert app.cv_json  # full structured CV is persisted
        assert app.cv_json["selected_experiences"] == [
            {
                "source_id": experience.id,
                "bullets": [
                    {"source_id": bullet.id, "text": bullet.text} for bullet in experience.bullets
                ],
            }
            for experience in get_profile().experiences
        ]
        assert app.status == "ready_for_form_submission"
        assert app.cv_pdf_path and Path(app.cv_pdf_path).exists()
        assert len(app.documents) >= 8  # CV/letter artifacts, CV JSON and semantic review
        reviews = [document for document in app.documents if document.doc_type == "document_review"]
        assert len(reviews) == 1
        assert json.loads(reviews[0].content) == reports[0].document_review
