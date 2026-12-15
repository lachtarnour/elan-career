"""Phase 3 — generate a CV-and-letter application dossier."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from smartapply.company_identity import is_known_publisher_name, publisher_reintroduced
from smartapply.concurrency import (
    application_publication,
    job_operation,
    project_catalog_publication,
)
from smartapply.config import get_settings
from smartapply.cv import CvAdapter, CvValidator
from smartapply.cv.motivation_validator import MotivationLetterValidator
from smartapply.cv.project_selection import require_profile_projects
from smartapply.cv.role_family import classify
from smartapply.database import session_scope, write_session_scope
from smartapply.database.models import Application, Job, JobStatus
from smartapply.language import resolve_document_language
from smartapply.llm import LLMProvider
from smartapply.pipeline.application_renderer import ApplicationDocumentRenderer
from smartapply.pipeline.apply.cv_writer import CvWriterMixin, _document_company_label
from smartapply.pipeline.apply.persistence import ApplicationPersistenceMixin
from smartapply.pipeline.output_paths import AtomicApplicationOutput
from smartapply.pipeline.reports import ApplyReport
from smartapply.pipeline.snapshots import PublicationSnapshot, check_cancelled
from smartapply.profile import Profile, get_profile


class Applier(ApplicationPersistenceMixin, CvWriterMixin):
    """Compose adaptation, validation, rendering and persistence."""

    def __init__(
        self,
        *,
        profile: Profile,
        llm: LLMProvider,
        adapter: CvAdapter,
        validator: CvValidator,
        renderer: ApplicationDocumentRenderer,
        stop_requested: Callable[[], bool] | None = None,
        use_global_profile: bool = False,
    ):
        self.stop_requested = stop_requested
        self.profile = profile
        self.use_global_profile = use_global_profile
        self.llm = llm
        self.adapter = adapter
        self.validator = validator
        self.renderer = renderer
        self.letter_validator = MotivationLetterValidator(profile)
        self.settings = get_settings()

    # ============================================================
    # Public API
    # ============================================================

    def apply(
        self,
        job_id: int,
        *,
        form_url: str | None = None,
        force_regenerate: bool = False,
        artifact_dir: Path | None = None,
        resume_application_id: int | None = None,
        reservation_callback: Callable[[ApplyReport], None] | None = None,
        publication_callback: Callable | None = None,
    ) -> ApplyReport:
        """Generate the CV and motivation letter for one analyzed offer."""
        check_cancelled(self.stop_requested)
        with job_operation(
            [job_id], operation="régénération" if force_regenerate else "génération"
        ):
            report = ApplyReport(job_id=job_id, application_id=None)
            created_reservation = self._reserve_application_id(
                report,
                force_regenerate=force_regenerate,
                resume_application_id=resume_application_id,
            )
            owns_publication = False
            retained = False
            try:
                with application_publication(report.job_id, report.application_id):
                    owns_publication = True
                    if reservation_callback is not None:
                        reservation_callback(report)
                        retained = True
                    check_cancelled(self.stop_requested)
                    return self._do_apply(
                        report=report,
                        form_url=form_url,
                        refresh_cache=force_regenerate,
                        artifact_dir=artifact_dir,
                        publication_callback=publication_callback,
                    )
            except Exception:
                if created_reservation and owns_publication and not retained:
                    self._release_application_reservation(report)
                raise

    # ============================================================
    # Unified apply path
    # ============================================================

    def _do_apply(
        self,
        *,
        report: ApplyReport,
        form_url: str | None = None,
        refresh_cache: bool = False,
        artifact_dir: Path | None = None,
        publication_callback: Callable | None = None,
    ) -> ApplyReport:
        job_id = report.job_id
        job, analysis = self._load_job_analysis(job_id)
        with session_scope() as session:
            application = session.get(Application, report.application_id)
            snapshot = PublicationSnapshot.capture(job, application)
            snapshot.validate(session.get(Job, job_id), application)
        check_cancelled(self.stop_requested)
        offer_language, language_observation = resolve_document_language(
            analysis.offer_language,
            f"{job.title}\n{job.cleaned_description or job.description or ''}",
        )
        if language_observation:
            report.validation_warnings.append(language_observation)
        document_company = _document_company_label(
            job.source_company,
            analysis.extracted_company_name,
            offer_language,
        )
        document_analysis = (
            analysis.model_copy(update={
                "extracted_company_name": "",
                "company_context": "",
                "offer_interest_points": [],
            })
            if not document_company
            else analysis
        )

        adapted, letter = self._generate_draft(
            job=job,
            analysis=document_analysis,
            offer_language=offer_language,
            document_company=document_company,
            report=report,
            refresh_cache=refresh_cache,
        )
        if is_known_publisher_name(analysis.extracted_company_name) and publisher_reintroduced(
            analysis.extracted_company_name,
            adapted.cv_title,
            adapted.professional_summary,
            letter.subject,
            letter.body,
        ):
            report.validation_errors.append("publisher_reintroduced")
        check_cancelled(self.stop_requested)
        self._validate_letter(letter, adapted, analysis, report, language=offer_language)
        self._validate_cv_offer_alignment(adapted, analysis, job.title, report)
        resolved_form_url = form_url or job.application_url
        report.form_url = resolved_form_url
        artifacts = AtomicApplicationOutput(
            self.settings.output_dir,
            report.application_id,
            final_dir=artifact_dir,
        )
        try:
            self.renderer.render_all(
                report=report,
                adapted=adapted,
                letter=letter,
                job_title=job.title,
                job_company=document_company,
                language=offer_language,
                role_family=classify(analysis, title=job.title),
                analysis=analysis,
                output_dir=artifacts.staging_dir,
                stop_requested=self.stop_requested,
            )

            check_cancelled(self.stop_requested)
            artifacts.prepare(report)
            # Text review findings remain advisory once every project can be rendered.
            status = JobStatus.READY_FOR_FORM_SUBMISSION
            report.status = status
            catalog_guard = project_catalog_publication() if self.use_global_profile else nullcontext()
            with catalog_guard, write_session_scope() as session:
                check_cancelled(self.stop_requested)
                snapshot.validate(
                    session.get(Job, job_id), session.get(Application, report.application_id)
                )
                current_profile = get_profile() if self.use_global_profile else self.profile
                require_profile_projects(adapted.selected_project_ids, current_profile)
                # From this point cancellation waits for the atomic section.
                artifacts.publish(report)
                self._persist_application(
                    report=report,
                    adapted=adapted,
                    letter=letter,
                    form_url=resolved_form_url,
                    status=status,
                    session=session,
                )
                if publication_callback is not None:
                    publication_callback(report, session)
                artifacts.mark_committed(session)

        except Exception:
            artifacts.rollback()
            raise
        artifacts.commit()
        return report
