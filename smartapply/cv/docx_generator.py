"""DOCX renderer matching the user's existing CV template.

Layout:
- Header: large name, italic summary, contact line.
- For each section (Professional Experience, Education, Skills, Projects,
  Languages, Certificates): blue underline title, then a 2-column table
  (left: dates+location, right: title + bullets).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.run import Run

from smartapply.cv.certificate_selection import selected_certificates
from smartapply.cv.education import EducationDisplay, education_entries_for_english
from smartapply.cv.links import split_bullet_with_links
from smartapply.cv.skill_profile import infer_skill_profile_id
from smartapply.llm import AdaptedCV
from smartapply.profile import (
    BulletLink,
    Certificate,
    Profile,
    Project,
    TemplateStyle,
)

# -------------------- XML helpers --------------------


def _add_bottom_border(paragraph, color_hex: str, size: int = 8) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), color_hex)
    pBdr.append(bottom)
    pPr.append(pBdr)


def _remove_table_borders(table) -> None:
    tbl = table._tbl
    tblPr = tbl.tblPr
    tblBorders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        tblBorders.append(el)
    tblPr.append(tblBorders)


def _link_run(run: Run, url: str, *, show_icon: bool = True, underline: bool = True) -> None:
    """Keep the label and its indicator in a single clickable Word hyperlink."""
    r_id = run.part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    if show_icon:
        run.add_text(" ↗")
    run.underline = underline
    run.font.color.rgb = RGBColor.from_string("1F4FD1")
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)
    run._r.addprevious(hyperlink)
    hyperlink.append(run._r)


# -------------------- Renderer --------------------


class CvDocxRenderer:
    """Render an ``AdaptedCV`` (or full profile) to a DOCX file."""

    def __init__(self, profile: Profile, style: TemplateStyle | None = None):
        self.profile = profile
        self.style = style or profile.template_style

    # ---- public API ----

    def render(self, adapted: AdaptedCV) -> DocxDocument:
        doc = Document()
        doc.styles["Normal"].font.bold = False
        self._set_margins(doc)
        self._write_header(doc, adapted)
        self._write_section(
            doc, "Professional Experience", lambda: self._write_experiences(doc, adapted)
        )
        if self.profile.education:
            self._write_section(doc, "Education", lambda: self._write_education(doc))
        self._write_section(doc, "Skills", lambda: self._write_skills(doc, adapted))
        if adapted.selected_project_ids and self.profile.projects:
            self._write_section(doc, "Projects", lambda: self._write_projects(doc, adapted))
        if self.profile.languages:
            self._write_section(doc, "Languages", lambda: self._write_languages(doc))
        certificates = selected_certificates(self.profile, adapted.selected_certificate_ids)
        if certificates:
            self._write_section(
                doc, "Certificates", lambda: self._write_certificates(doc, certificates)
            )
        return doc

    def save(self, adapted: AdaptedCV, path: str | Path) -> Path:
        doc = self.render(adapted)
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out))
        return out

    # ---- internals ----

    def _set_margins(self, doc: DocxDocument) -> None:
        for section in doc.sections:
            section.top_margin = Cm(1.5)
            section.bottom_margin = Cm(1.5)
            section.left_margin = Cm(1.8)
            section.right_margin = Cm(1.8)

    def _write_header(self, doc: DocxDocument, adapted: AdaptedCV) -> None:
        p_name = doc.add_paragraph()
        run = p_name.add_run(self.profile.identity.full_name)
        run.bold = False
        run.font.size = Pt(self.style.title_font_size)
        run.font.name = self.style.font_family
        run.font.color.rgb = RGBColor.from_string(self.style.text_color_hex)

        if adapted.cv_title:
            p_title = doc.add_paragraph()
            r = p_title.add_run(adapted.cv_title)
            r.italic = True
            r.font.size = Pt(self.style.body_font_size + 1)
            r.font.color.rgb = RGBColor.from_string(self.style.muted_color_hex)

        if adapted.professional_summary:
            p_summary = doc.add_paragraph()
            r = p_summary.add_run(adapted.professional_summary)
            r.italic = True
            r.font.size = Pt(self.style.body_font_size)
            r.font.color.rgb = RGBColor.from_string(self.style.text_color_hex)

        identity = self.profile.identity
        contact_bits = [
            (identity.email, f"mailto:{identity.email}", False),
            (identity.phone, None, False),
            (identity.location, None, False),
            (identity.github, identity.github, False),
            (identity.linkedin, identity.linkedin, False),
            (identity.website, identity.website, True),
        ]
        p_contact = doc.add_paragraph()
        for label, url, show_icon in contact_bits:
            if not label:
                continue
            if p_contact.text:
                p_contact.add_run("  |  ").font.size = Pt(self.style.body_font_size)
            run = p_contact.add_run(str(label))
            run.font.size = Pt(self.style.body_font_size)
            run.font.color.rgb = RGBColor.from_string(self.style.muted_color_hex)
            if url:
                _link_run(run, str(url), show_icon=show_icon)
        p_contact.paragraph_format.space_after = Pt(6)

    def _write_section(self, doc: DocxDocument, title: str, body: Callable[[], None]) -> None:
        doc.add_paragraph()  # spacer
        p = doc.add_paragraph()
        run = p.add_run(title)
        run.bold = False
        run.font.size = Pt(self.style.section_font_size)
        run.font.color.rgb = RGBColor.from_string(self.style.primary_color_hex)
        run.font.name = self.style.font_family
        _add_bottom_border(p, self.style.primary_color_hex)
        body()

    def _two_col_row(
        self, doc: DocxDocument, left: str, right_writer: Callable[[object], None]
    ) -> None:
        table = doc.add_table(rows=1, cols=2)
        _remove_table_borders(table)
        table.autofit = False
        left_w = Cm(self.style.left_column_width_cm)
        right_w = Cm(16.5 - self.style.left_column_width_cm)
        table.columns[0].width = left_w
        table.columns[1].width = right_w
        cell_left, cell_right = table.rows[0].cells
        cell_left.width = left_w
        cell_right.width = right_w

        p_left = cell_left.paragraphs[0]
        r = p_left.add_run(left)
        r.font.size = Pt(self.style.body_font_size)
        r.font.color.rgb = RGBColor.from_string(self.style.muted_color_hex)

        right_writer(cell_right)

    # ---- sections content ----

    def _write_experiences(self, doc: DocxDocument, adapted: AdaptedCV) -> None:
        exp_by_id = {e.id: e for e in self.profile.experiences}
        for exp_adapted in adapted.selected_experiences:
            src = exp_by_id.get(exp_adapted.source_id)
            if src is None:
                continue
            left = f"{src.start_date} – {src.end_date}\n{src.location}"
            source_links_by_id = {b.id: b.links for b in src.bullets}

            def _writer(cell, src=src, exp_adapted=exp_adapted, links_by_id=source_links_by_id):
                p_title = cell.paragraphs[0]
                r1 = p_title.add_run(f"{src.title}, ")
                r1.bold = False
                r1.font.size = Pt(self.style.body_font_size + 0.5)
                r2 = p_title.add_run(src.company)
                r2.font.size = Pt(self.style.body_font_size + 0.5)
                if src.url:
                    _link_run(r2, str(src.url), show_icon=False, underline=False)
                for bullet in exp_adapted.bullets:
                    p = cell.add_paragraph(style=None)
                    p.paragraph_format.left_indent = Cm(0.3)
                    self._write_bullet_runs(
                        p,
                        bullet.text,
                        links_by_id.get(bullet.source_id, []),
                    )

            self._two_col_row(doc, left, _writer)

    def _write_bullet_runs(
        self,
        paragraph,
        text: str,
        links: list[BulletLink],
    ) -> None:
        font_size = Pt(self.style.body_font_size)
        prefix_run = paragraph.add_run("• ")
        prefix_run.font.size = font_size
        for segment in split_bullet_with_links(text, links):
            run = paragraph.add_run(segment.text)
            run.font.size = font_size
            if segment.url:
                _link_run(run, segment.url)

    def _write_education(self, doc: DocxDocument) -> None:
        for deg in education_entries_for_english(self.profile.education):
            start = deg.start_date or str(deg.start_year)
            end = deg.end_date or str(deg.end_year)
            left = f"{start} – {end}"

            def _writer(cell, deg: EducationDisplay = deg):
                p = cell.paragraphs[0]
                label = f"{deg.title} – {deg.field}" if deg.field else deg.title
                r1 = p.add_run(label)
                r1.bold = False
                r1.font.size = Pt(self.style.body_font_size + 0.5)
                if deg.url:
                    _link_run(r1, str(deg.url))
                p2 = cell.add_paragraph()
                r3 = p2.add_run(deg.institution)
                r3.font.size = Pt(self.style.body_font_size)
                r3.font.color.rgb = RGBColor.from_string(self.style.muted_color_hex)

            self._two_col_row(doc, left, _writer)

    def _write_skills(self, doc: DocxDocument, adapted: AdaptedCV) -> None:
        by_id = {c.id: c for c in self.profile.skills.categories}
        selected = self._selected_skills(adapted)
        if selected:
            for cid, skills in selected.items():
                cat = by_id.get(cid)
                if cat is None or not skills:
                    continue
                p = doc.add_paragraph()
                r1 = p.add_run(f"{cat.name}: ")
                r1.bold = False
                r1.font.size = Pt(self.style.body_font_size)
                r2 = p.add_run(", ".join(skills))
                r2.font.size = Pt(self.style.body_font_size)
            return

        profile_id = (
            adapted.skills_profile_id
            if self.profile.skills.profile_by_id(adapted.skills_profile_id) is not None
            else self._infer_skill_profile_id(adapted)
        )
        merged = self.profile.skills.effective_category_skills(profile_id)
        if merged:
            for cid, skills in merged.items():
                cat = by_id.get(cid)
                if cat is None or not skills:
                    continue
                p = doc.add_paragraph()
                r1 = p.add_run(f"{cat.name}: ")
                r1.bold = False
                r1.font.size = Pt(self.style.body_font_size)
                r2 = p.add_run(", ".join(skills))
                r2.font.size = Pt(self.style.body_font_size)
            return

        ordered_ids = [cid for cid in adapted.skills_order if cid in by_id] + [
            cid for cid in by_id if cid not in adapted.skills_order
        ]
        for cid in ordered_ids:
            cat = by_id[cid]
            p = doc.add_paragraph()
            r1 = p.add_run(f"{cat.name}: ")
            r1.bold = False
            r1.font.size = Pt(self.style.body_font_size)
            r2 = p.add_run(", ".join(cat.skills))
            r2.font.size = Pt(self.style.body_font_size)

    def _selected_skills(self, adapted: AdaptedCV) -> dict[str, list[str]]:
        if not adapted.selected_skills:
            return {}
        by_id = {c.id: c for c in self.profile.skills.categories}
        canonical = {skill.lower(): skill for skill in self.profile.skills.allowed_skills}
        ordered_ids = [cid for cid in adapted.skills_order if cid in by_id] + [
            block.category_id
            for block in adapted.selected_skills
            if block.category_id in by_id and block.category_id not in adapted.skills_order
        ]
        selected_by_category = {
            block.category_id: block.skills for block in adapted.selected_skills
        }
        selected: dict[str, list[str]] = {}
        for cid in ordered_ids:
            skills: list[str] = []
            seen: set[str] = set()
            for skill in selected_by_category.get(cid, []):
                canonical_skill = canonical.get(skill.lower())
                if canonical_skill and canonical_skill not in seen:
                    skills.append(canonical_skill)
                    seen.add(canonical_skill)
            if skills:
                selected[cid] = skills
        return selected

    def _infer_skill_profile_id(self, adapted: AdaptedCV) -> str | None:
        context_bits = [
            adapted.cv_title,
            adapted.professional_summary,
            " ".join(adapted.selected_project_ids),
            " ".join(bullet.text for exp in adapted.selected_experiences for bullet in exp.bullets),
        ]
        return infer_skill_profile_id(self.profile, " ".join(context_bits))

    def _write_projects(self, doc: DocxDocument, adapted: AdaptedCV) -> None:
        by_id = {p.id: p for p in self.profile.projects}
        for pid in adapted.selected_project_ids:
            proj = by_id.get(pid)
            if proj is None:
                continue
            self._write_project_line(doc, proj)

    def _write_project_line(self, doc: DocxDocument, proj: Project) -> None:
        p = doc.add_paragraph()
        bullet_run = p.add_run("• ")
        bullet_run.font.size = Pt(self.style.body_font_size)
        name = p.add_run(proj.name)
        name.bold = False
        name.font.size = Pt(self.style.body_font_size)
        if proj.url:
            _link_run(name, str(proj.url))
        desc = p.add_run(f"  {proj.description}")
        desc.font.size = Pt(self.style.body_font_size)
        if proj.demo_url:
            desc.add_text(" ")
            demo = p.add_run("View the demo")
            demo.font.size = Pt(self.style.body_font_size)
            _link_run(demo, str(proj.demo_url))

    def _write_languages(self, doc: DocxDocument) -> None:
        p = doc.add_paragraph()
        bits = []
        for lang in self.profile.languages:
            bits.append(f"{lang.name} — {lang.level}")
        r = p.add_run(" | ".join(bits))
        r.font.size = Pt(self.style.body_font_size)

    def _write_certificates(self, doc: DocxDocument, certificates: list[Certificate]) -> None:
        paragraph = doc.add_paragraph()
        font_size = Pt(self.style.body_font_size)
        name_color = RGBColor.from_string(self.style.text_color_hex)
        for index, cert in enumerate(certificates):
            if index:
                paragraph.add_run(" | ").font.size = font_size
            name = paragraph.add_run(cert.name)
            name.font.size = font_size
            if cert.url:
                _link_run(name, str(cert.url), underline=False)
            name.font.color.rgb = name_color
