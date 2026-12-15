"""Permanent deletion of offers, database rows and dossier files."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import joinedload

from smartapply.concurrency import application_publication, job_operation
from smartapply.config import get_settings
from smartapply.database import session_scope, write_session_scope
from smartapply.database.models import Application, Job, JobStatus
from smartapply.database.repository.offer_deletion import (
    assert_no_active_batch,
    confirmed_offer_ids,
    erase_offer_rows,
)
from smartapply.database.session import ensure_startup_maintenance_complete
from smartapply.jobsearch.offer_state import offer_state
from smartapply.jobsearch.status import READY_APPLICATION_STATUSES
from smartapply.pipeline.output_deletion import (
    ApplicationOutputDeletion,
    owned_application_directory,
)
from smartapply.pipeline.output_publication import recover_application_publication
from smartapply.pipeline.process.analysis_admission import is_current_analysis_candidate


@dataclass(frozen=True)
class OfferDeletionResult:
    job_ids: tuple[int, ...]
    application_ids: tuple[int, ...]
    files_removed: bool


def _load_groups(session, job_ids: list[int], status: str) -> list[Job]:
    ids = confirmed_offer_ids(session, job_ids)
    assert_no_active_batch(session, ids)
    jobs = list(
        session.scalars(
            select(Job)
            .options(
                joinedload(Job.application).joinedload(Application.documents),
                joinedload(Job.analysis),
                joinedload(Job.score),
            )
            .where(Job.id.in_(ids))
        ).unique()
    )
    by_id = {job.id: job for job in jobs}
    if not all(job_id in by_id for job_id in job_ids):
        raise ValueError("Une offre a déjà été supprimée. Actualisez la liste.")
    for job in jobs:
        app = job.application
        if status == JobStatus.ANALYZED:
            if app and (
                app.status != JobStatus.ANALYZED
                or app.form_submitted_at
                or app.cv_json
                or app.cv_docx_path
                or app.cv_pdf_path
                or app.documents
                or app.notes
                or app.validation_warnings
                or app.form_submission_url
                or app.ready_at
            ):
                raise ValueError("Une offre liée possède un dossier de candidature. Supprimez-le depuis Prêt.")
        elif app and (app.status not in READY_APPLICATION_STATUSES or app.form_submitted_at):
            raise ValueError("Seuls les dossiers prêts et non envoyés peuvent être supprimés ici.")
    for job_id in job_ids:
        job = by_id[job_id]
        if status == JobStatus.ANALYZED:
            if offer_state(job).status != status:
                raise ValueError("Cette offre n’est plus dans Analysé. Actualisez la liste.")
        elif job.application is None or offer_state(job).status != status:
            raise ValueError("Cette offre n’est plus prête. Actualisez la liste avant de continuer.")
    return jobs


def delete_ready_offer(job_id: int) -> OfferDeletionResult:
    return delete_offers([job_id], JobStatus.READY_FOR_FORM_SUBMISSION)


def delete_analyzed_offer(job_id: int) -> OfferDeletionResult:
    return delete_offers([job_id], JobStatus.ANALYZED)


def delete_analysis_offer(job_id: int) -> OfferDeletionResult:
    return delete_offers([job_id], JobStatus.SCRAPED)


def delete_offers(job_ids: list[int], status: str) -> OfferDeletionResult:
    """Validate the whole selection before deleting offers and confirmed copies."""
    if not job_ids:
        return OfferDeletionResult((), (), True)
    if status not in {JobStatus.SCRAPED, JobStatus.ANALYZED, JobStatus.READY_FOR_FORM_SUBMISSION}:
        raise ValueError("Ce filtre ne permet pas de supprimer une sélection d’offres.")
    ensure_startup_maintenance_complete()
    with job_operation(job_ids, operation="suppression définitive"):
        if status == JobStatus.SCRAPED:
            return _delete_analysis_offers(job_ids)
        return _delete_offers_with_dossiers(job_ids, status)


def _delete_offers_with_dossiers(job_ids: list[int], status: str) -> OfferDeletionResult:
    with ExitStack() as locks:
        with session_scope() as session:
            jobs = _load_groups(session, job_ids, status)
            ids = {job.id for job in jobs}
            applications = {job.application.id: job.id for job in jobs if job.application}
        for application_id in sorted(applications):
            locks.enter_context(application_publication(applications[application_id], application_id))
        # A committed publication can still retain its backup after a cleanup
        # error. Resolve its journal before staging the dossier for deletion.
        for application_id in applications:
            recover_application_publication(application_id)
        with session_scope() as session:
            jobs = _load_groups(session, job_ids, status)
            if {job.id for job in jobs} != ids:
                raise ValueError("Les copies de cette offre ont changé. Actualisez la liste.")
            if {job.application.id: job.id for job in jobs if job.application} != applications:
                raise ValueError("Le dossier a changé. Actualisez la liste.")
            directories = {
                job.application.id: owned_application_directory(
                    session, job.application, get_settings().output_dir
                )
                for job in jobs
                if job.application
            }
        output = ApplicationOutputDeletion(directories)
        output.prepare()
        try:
            with write_session_scope() as session:
                if session.bind.dialect.name == "sqlite":
                    session.execute(text("BEGIN IMMEDIATE"))
                jobs = _load_groups(session, job_ids, status)
                if {job.id for job in jobs} != ids:
                    raise ValueError("Les copies de cette offre ont changé. Actualisez la liste.")
                current = {
                    job.application.id: owned_application_directory(
                        session, job.application, get_settings().output_dir
                    )
                    for job in jobs
                    if job.application
                }
                if current != directories:
                    raise ValueError("Le dossier a changé. Actualisez la liste.")
                output.stage()
                erase_offer_rows(session, jobs)
                output.mark_committed(session)
        except Exception:
            output.rollback()
            raise
        return OfferDeletionResult(tuple(sorted(ids)), tuple(sorted(directories)), output.finish())


def _delete_analysis_offers(job_ids: list[int]) -> OfferDeletionResult:
    with write_session_scope() as session:
        if session.bind.dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        for job_id in job_ids:
            job = session.get(Job, job_id)
            if job is None or not is_current_analysis_candidate(session, job):
                raise ValueError("Cette offre n’est plus dans À analyser. Actualisez la liste.")
        ids = confirmed_offer_ids(session, job_ids)
        assert_no_active_batch(session, ids)
        jobs = list(session.scalars(select(Job).where(Job.id.in_(ids))).unique())
        if any(job.application is not None for job in jobs):
            raise ValueError("Une offre liée possède un dossier de candidature. Supprimez-le depuis Prêt.")
        erase_offer_rows(session, jobs)
        return OfferDeletionResult(tuple(sorted(ids)), (), True)
