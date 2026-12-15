"""Persist and query the application history by employer."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable
from datetime import datetime
from functools import lru_cache

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from smartapply.company_identity import document_company_name
from smartapply.database.models import (
    Application,
    ApplicationEmployer,
    CompanyApplicationSend,
    Job,
    JobAnalysis,
    JobStatus,
)

# Exact labels attested in listings for the same recruiting organization.
# Keep named subsidiaries and other employers with a shared prefix distinct.
_EMPLOYER_ALIASES = {
    "act digital emea alter solutions": "act digital france",
    "amaris": "amaris consulting",
    "amaris consulting part of mantu": "amaris consulting",
    "axa en france": "axa france",
    "banque delubac cie": "delubac cie",
    "betclic group": "betclic",
    "bureaudestalents": "bureau des talents",
    "compagnie de saint gobain": "saint gobain",
    "cs": "cs group",
    "davidson": "davidson consulting",
    "direction recrutement de domusvi": "domusvi france",
    "efficient ip": "efficientip",
    "ikiway cabinet de recrutement": "ikiway",
    "inrae occitanie toulouse": "inrae",
    "ippon": "ippon technologies",
    "jems group": "jems",
    "s you france": "s you",
    "sii": "groupe sii",
    "skapa agency": "skapa",
    "societe pour l informatique industrielle": "groupe sii",
    "sopra steria group": "sopra steria",
    "soprasteria": "sopra steria",
    "team is": "teamis",
}

_INTERMEDIARIES = {
    "collective work", "ensimag alumni", "free work", "groupe talents handicap", "jobgether",
}


@lru_cache(maxsize=4096)
def application_employer(source: str | None, extracted: str | None) -> tuple[str | None, str]:
    from smartapply.dedup import normalize_company

    for candidate in (extracted, source):
        if not isinstance(candidate, str):
            continue
        name = document_company_name(candidate)
        key = normalize_company(name)
        if key and key not in _INTERMEDIARIES:
            return _EMPLOYER_ALIASES.get(key, key), name
    return None, ""


def application_employer_key(source: str | None, extracted: str | None) -> str | None:
    return application_employer(source, extracted)[0]


def _offer_employer_name():
    path = "$.extracted_company_name"
    return func.coalesce(
        Job.verified_employer_name,
        case((func.json_type(JobAnalysis.raw_response, path) == "text",
              func.json_extract(JobAnalysis.raw_response, path))),
    )


def _insert_sends(
    session: Session, rows: Iterable[tuple[int, datetime, str | None, str]],
) -> None:
    employers = {}
    sends = []
    for application_id, sent_at, key, name in rows:
        if key is not None:
            employers[key] = {"name_key": key, "name": name}
        sends.append({"application_id": application_id, "employer_key": key, "sent_at": sent_at})
    if employers:
        session.execute(insert(ApplicationEmployer).on_conflict_do_nothing(
            index_elements=[ApplicationEmployer.name_key],
        ), list(employers.values()))
    if sends:
        statement = insert(CompanyApplicationSend)
        session.execute(statement.on_conflict_do_update(
            index_elements=[CompanyApplicationSend.application_id],
            set_={"employer_key": statement.excluded.employer_key},
            where=CompanyApplicationSend.employer_key.is_distinct_from(statement.excluded.employer_key),
        ), sends)


def record_application_send(session: Session, application: Application, sent_at: datetime) -> None:
    job = application.job
    raw = job.analysis.raw_response if job is not None and job.analysis is not None else None
    extracted = raw.get("extracted_company_name") if isinstance(raw, dict) else None
    name = job.verified_employer_name if job else None
    key, name = application_employer(
        job.source_company if job else None, name or (extracted if isinstance(extracted, str) else None),
    )
    if key is None and session.get(CompanyApplicationSend, application.id) is not None:
        return
    _insert_sends(session, [(application.id, sent_at, key, name)])


def backfill_company_sends(session: Session) -> None:
    """Reconcile historical employer labels while preserving each receipt's first send date."""
    rows = session.execute(
        select(
            Application.id,
            func.coalesce(CompanyApplicationSend.sent_at, Application.form_submitted_at, Application.updated_at).label("sent_at"),
            Job.source_company,
            _offer_employer_name().label("extracted"),
            CompanyApplicationSend.application_id.label("receipt_id"),
            CompanyApplicationSend.employer_key,
            ApplicationEmployer.name.label("historical_name"),
        )
        .join(Job, Job.id == Application.job_id)
        .outerjoin(JobAnalysis, JobAnalysis.job_id == Job.id)
        .outerjoin(CompanyApplicationSend, CompanyApplicationSend.application_id == Application.id)
        .outerjoin(ApplicationEmployer, ApplicationEmployer.name_key == CompanyApplicationSend.employer_key)
        .where(or_(
            CompanyApplicationSend.application_id.is_not(None),
            Application.form_submitted_at.is_not(None),
            Application.status.in_([JobStatus.SENT, JobStatus.INTERVIEW]),
        ))
        .order_by(Application.id)
    )
    changed = []
    for row in rows:
        key, name = application_employer(row.source_company, row.extracted)
        if key is None:
            key, name = application_employer(row.historical_name, None)
        if row.receipt_id is None or row.employer_key != key:
            changed.append((row.id, row.sent_at, key, name))
    _insert_sends(session, changed)


def _first_company_sends():
    sent_job = Job.__table__.alias("sent_job")
    # Follow confirmed links in both directions. The smallest member ID is a
    # stable group identifier even for legacy chains, cycles and missing roots.
    links = (
        select(Application.job_id.label("origin"), Application.job_id.label("member"))
        .join(CompanyApplicationSend, CompanyApplicationSend.application_id == Application.id)
        .cte("sent_offer_links", recursive=True)
    )
    links = links.union(
        select(links.c.origin, sent_job.c.canonical_job_id)
        .join(sent_job, sent_job.c.id == links.c.member)
        .where(sent_job.c.canonical_job_id.is_not(None)),
        select(links.c.origin, sent_job.c.id)
        .join(sent_job, sent_job.c.canonical_job_id == links.c.member),
    )
    groups = select(
        links.c.origin, func.min(links.c.member).label("group_id"),
    ).group_by(links.c.origin).subquery()
    employer = CompanyApplicationSend.employer_key
    sent_at = CompanyApplicationSend.sent_at
    # Prefer the named canonical receipt, then the earliest named alias.
    # Every receipt participates in the first date, including anonymous ones.
    return (
        select(
            employer,
            func.min(sent_at).over(partition_by=groups.c.group_id).label("first_sent_at"),
            func.row_number().over(
                partition_by=groups.c.group_id,
                order_by=(employer.is_(None), sent_job.c.canonical_job_id.is_not(None),
                          sent_at, Application.id),
            ).label("position"),
        )
        .select_from(CompanyApplicationSend)
        .join(Application, Application.id == CompanyApplicationSend.application_id)
        .join(sent_job, sent_job.c.id == Application.job_id)
        .join(groups, groups.c.origin == sent_job.c.id)
        .subquery()
    )


def company_send_count(now: datetime):
    """SQL expression for the current offer, including offers ingested later."""
    month_index = now.year * 12 + now.month - 3
    year, month = divmod(month_index, 12)
    month += 1
    cutoff = now.replace(year=year, month=month, day=min(now.day, monthrange(year, month)[1]))
    key = func.elan_application_employer_key(Job.source_company, _offer_employer_name())
    sends = _first_company_sends()
    totals = select(
        sends.c.employer_key, func.count().label("total"),
    ).where(
        sends.c.position == 1, sends.c.first_sent_at.between(cutoff, now),
    ).group_by(sends.c.employer_key).subquery()
    count = (
        select(totals.c.total).where(totals.c.employer_key == key)
        .correlate(Job, JobAnalysis)
        .scalar_subquery()
    )
    return case((key.is_not(None), func.coalesce(count, 0)))
