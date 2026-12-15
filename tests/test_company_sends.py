from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from smartapply.database import init_db, session_scope
from smartapply.database.models import (
    Application,
    ApplicationEmployer,
    CompanyApplicationSend,
    Job,
    JobAnalysis,
    JobStatus,
)
from smartapply.database.repository.applications import update_application_tracking
from smartapply.database.repository.company_sends import application_employer_key
from smartapply.desktop.services import DesktopService


def test_company_history_backfills_and_follows_new_offers(isolated_db):
    now = datetime.now(timezone.utc)

    def offer(session, label, company, *, extracted=None, analyzed=False):
        job = Job(
            external_id=label, title=label, source_company=company, source="manual",
            description=label, analyzed_at=now if analyzed else None,
            status=JobStatus.ANALYZED if analyzed else JobStatus.SCRAPED,
        )
        if extracted:
            job.analysis = JobAnalysis(raw_response={"extracted_company_name": extracted})
        session.add(job)
        session.flush()
        return job

    with session_scope() as session:
        sent = offer(session, "Sent", "LinkedIn", extracted="Acme SAS")
        older = offer(session, "Older", "Acme")
        alias = offer(session, "Confirmed duplicate", "Acme")
        alias.canonical_job_id = sent.id
        session.add_all([
            Application(job=sent, status=JobStatus.ARCHIVED, form_submitted_at=now - timedelta(days=10)),
            Application(job=alias, status=JobStatus.ARCHIVED, form_submitted_at=now - timedelta(days=5)),
            Application(job=older, status=JobStatus.SENT, updated_at=now - timedelta(days=70)),
        ])

    init_db(run_maintenance=False)
    init_db(run_maintenance=False)

    with session_scope() as session:
        assert session.scalar(select(func.count()).select_from(CompanyApplicationSend)) == 3
        newer = offer(session, "New analysis", "ACME", analyzed=True)
        other = offer(session, "Unrelated analysis", "Boreal", analyzed=True)
        hidden = offer(session, "Undisclosed", "Entreprise non communiquée", analyzed=True)
        ready = offer(session, "Ready", "Jobgether", extracted="Acme", analyzed=True)
        app = Application(job=ready, status=JobStatus.READY_FOR_FORM_SUBMISSION, cv_pdf_path="cv.pdf")
        session.add(app)
        session.flush()
        analyzed_id, other_id, hidden_id, ready_id, app_id = newer.id, other.id, hidden.id, ready.id, app.id

    service = DesktopService()
    filters = {"status": JobStatus.ANALYZED, "sort_key": "company_sends", "sort_ascending": False}
    page = service.list_jobs_page(**filters, page=0, page_size=1)
    assert page["total"] == 3
    assert [(row.id, row.company_sends_two_months) for row in page["rows"]] == [(analyzed_id, 1)]
    assert service.list_jobs(**filters, ids_only=True) == [analyzed_id, other_id, hidden_id]
    ready_rows = service.list_jobs(status=JobStatus.READY_FOR_FORM_SUBMISSION)
    assert [(row.id, row.company_sends_two_months) for row in ready_rows] == [(ready_id, 1)]

    assert service.mark_job_sent(ready_id)
    with session_scope() as session:
        timestamp = session.get(CompanyApplicationSend, app_id).sent_at
        tracked = update_application_tracking(session, app_id, form_submitted=True)
        assert tracked.form_submitted_at == timestamp
    assert service.archive_application(app_id)
    assert service.list_jobs(**filters)[0].company_sends_two_months == 2


@pytest.mark.parametrize(("first", "second"), [
    ("SOPRA STERIA GROUP", "Sopra Steria"),
    ("Bureaudestalents", "Bureau des Talents"),
    ("EFFICIENT IP", "EfficientIP"),
    ("Ippon", "IPPON Technologies"),
    ("Société pour l’informatique industrielle", "Groupe SII"),
    ("S&You France", "S&You"),
])
def test_verified_employer_labels_share_history(first, second):
    assert application_employer_key(first, None) == application_employer_key(second, None)


def test_history_reconciles_old_receipts_without_redating_them(isolated_db):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_scope() as session:
        old_key = "sopra steria group"
        session.add(ApplicationEmployer(name_key=old_key, name="Sopra Steria Group"))
        for i, (company, key, age) in enumerate([
            ("SOPRA STERIA GROUP", old_key, 10),
            ("Sopra Steria", None, 15),
            ("SOPRA STERIA GROUP", old_key, 90),
        ]):
            job = Job(external_id=f"sent-{i}", title="IA", source_company=company,
                      source="manual", description="IA")
            app = Application(job=job, status=JobStatus.SENT, updated_at=now)
            session.add(app)
            session.flush()
            session.add(CompanyApplicationSend(
                application_id=app.id, employer_key=key, sent_at=now - timedelta(days=age),
            ))
        for company in ("Sopra Steria", "SOPRA STERIA GROUP", "Sopra Steria Next"):
            session.add(Job(external_id=company, title="IA", source_company=company,
                            source="manual", description="IA", analyzed_at=now))
    init_db(run_maintenance=False)
    init_db(run_maintenance=False)
    rows = DesktopService().list_jobs(status=JobStatus.ANALYZED)
    assert {row.company: row.company_sends_two_months for row in rows} == {
        "Sopra Steria": 2, "SOPRA STERIA GROUP": 2, "Sopra Steria Next": 0,
    }
    with session_scope() as session:
        receipts = session.scalars(select(CompanyApplicationSend).order_by(
            CompanyApplicationSend.application_id
        )).all()
        assert [r.sent_at for r in receipts] == [now - timedelta(days=n) for n in (10, 15, 90)]


def test_verified_employer_on_a_masked_listing_is_searchable_and_counted(isolated_db):
    with session_scope() as session:
        for label in ("submitted", "new"):
            job = Job(external_id=label, title="Data", source_company="Jobgether",
                      source="manual", description="Data", analyzed_at=datetime.now(timezone.utc))
            job.verified_employer_name = "Acme"
            session.add(job)
            session.flush()
            if label == "submitted":
                app = Application(job=job, status=JobStatus.ANALYZED)
                session.add(app)
                session.flush()
                update_application_tracking(session, app.id, form_submitted=True)
    rows = DesktopService().list_jobs(status=JobStatus.ANALYZED, search="Acme")
    assert [(r.company, r.company_sends_two_months) for r in rows] == [("Acme", 1)]


def test_confirmed_aliases_share_the_first_send_even_across_labels_and_months(isolated_db):
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        parent = None
        for i, (company, age) in enumerate([("Acme", 80), ("Agency", 5), ("Acme", 3)]):
            job = Job(external_id=f"alias-{i}", title="IA", source_company=company,
                      source="manual", description="IA", canonical_job_id=parent)
            session.add(job)
            session.flush()
            parent = job.id
            session.add(Application(job=job, status=JobStatus.SENT,
                                    form_submitted_at=now - timedelta(days=age)))
        for company in ("Acme", "Agency"):
            session.add(Job(external_id=company, title="IA", source_company=company,
                            source="manual", description="IA", analyzed_at=now))
    init_db(run_maintenance=False)
    rows = DesktopService().list_jobs(status=JobStatus.ANALYZED)
    assert {row.company: row.company_sends_two_months for row in rows} == {"Acme": 0, "Agency": 0}
