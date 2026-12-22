"""Local visual regression samples. Uses synthetic offers, no provider or network."""
import argparse
import json
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path

from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader

from app.models.candidate import CandidateProfile
from app.models.job import JobAnalysis, JobRequest
from app.models.resume import TailoredResume
from app.services.analysis_validator import AnalysisValidator
from app.services.docx_generator import _generate_docx_local
from app.services.fact_validator import FactValidator
from app.services.pdf_date_audit import audit_date_association
from app.services.pdf_generator import PDFGenerator
from app.services.resume_editorial import editorial_issues
from app.services.resume_export import prepare_resume
from app.services.skills_bank import SkillsBank
from scripts.semantic_resume_reference import render_html_resume
from scripts.variant_offers import EXTRA_OFFERS

OFFERS = {
    'Linux Support Engineer': 'Linux server administration\nNetworking\nLinux troubleshooting\nSSH\n'
                              'Customer support\nPreferred skills\nVMware ESXi\nBash',
    'DevOps Engineer': 'Docker\nKubernetes\nLinux\nGitHub Actions\nDeployment automation\nPreferred skills\nPython',
    'Data Scientist': 'Python\nMachine learning\nSQL\nModel evaluation\nPreferred skills\npandas\nscikit-learn',
    **EXTRA_OFFERS,
}


def verify_files(html, path, *, ats_entries=()):
    """Compare rendered evidence, not just file headers or page counts."""
    def key(text):
        return re.sub(r'\W+', '', unicodedata.normalize('NFKC', text).casefold())
    source = BeautifulSoup(html, 'html.parser')
    expected = [key(n.get_text(' ', strip=True)) for n in source.select('section p, section li, section h3')]
    reader = PdfReader(path)
    assert 1 <= len(reader.pages) <= 2
    assert all(page.extract_text().strip() and abs(float(page.mediabox.height) - 842) < 1 for page in reader.pages)
    text = key(' '.join(page.extract_text() for page in reader.pages))
    assert all(fragment in text for fragment in expected), path
    if path.stem.endswith('ats_classic'):
        extracted = subprocess.check_output(['pdftotext', str(path), '-']).decode()
        assert not audit_date_association(extracted, ats_entries), path
        stream = key(extracted)
        position = 0
        for heading in source.select('section h2'):
            label = key(heading.get_text())
            position = stream.find(label, position)
            assert position >= 0, (path, label)
            position += len(label)
    return len(reader.pages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New private output directory')
    parser.add_argument('--data', type=Path, default=Path('data'))
    parser.add_argument('--offer-json', type=Path, action='append', default=[],
                        help='Also render a local JobRequest JSON without calling a model')
    args = parser.parse_args()
    os.umask(0o077)
    args.output.mkdir(mode=0o700, exist_ok=False)
    profile = CandidateProfile.model_validate_json((args.data / 'master_profile.json').read_bytes())
    bank = SkillsBank(args.data / 'skills.json', profile)
    generator = PDFGenerator(Path('templates'), Path('static'), args.data, isolated=False)
    measurements = []
    jobs = [JobRequest(company='Example', role=role, job_description='Requirements\n' + conditions)
            for role, conditions in OFFERS.items()]
    jobs.extend(JobRequest.model_validate_json(path.read_bytes()) for path in args.offer_json)
    for job in jobs:
        started = time.monotonic()
        role = job.role
        label = role if job.company == 'Example' else f'{role} - {job.company}'
        stem = re.sub(r'[^\w.-]+', '-', label)
        raw = JobAnalysis(company=job.company, role=role, strong_matches=[], partial_matches=[],
                          missing_requirements=[], recommendation='REVIEW', match_level='LOW')
        analysis = AnalysisValidator(profile, bank).validate(raw, role + '\n' + job.job_description)
        validator = FactValidator(profile, bank, analysis)
        checked = validator.validate(TailoredResume(headline='', professional_summary='', core_skills=[], experience=[]), job)
        guide = {}
        resume, warnings = generator.fit_resume(prepare_resume(checked.resume, profile), profile, guide, template_name='ats_classic',
            job_text=role + '\n' + job.job_description, prefer_one_page=True, fact_validator=validator)
        resume = prepare_resume(resume, profile)
        for exp in resume.experience:
            for bullet in exp.bullets:
                entries = validator.catalog.valid(bullet.source_fact_ids, kind='experience')
                assert entries and all(profile.experience[e.owner_index].company == exp.company for e in entries)
        for project in resume.projects:
            entries = validator.catalog.valid(project.source_fact_ids, kind='project')
            assert entries and all(e.owner_name == project.name for e in entries)
            assert set(project.technologies) <= set(next(p for p in profile.projects if p.name == project.name).technologies)
        assert all(bank.eligible(bank.get(s)) for s in resume.selected_skill_ids)
        print(role, resume.professional_summary, editorial_issues(resume, profile), flush=True)
        html = render_html_resume(resume, profile)
        (args.output / f'{stem}.html').write_text(html, encoding='utf-8')
        for layout in ['modern_sidebar', 'ats_classic']:
            rendering = time.monotonic()
            path = args.output / f'{stem}-{layout}.pdf'
            layout_guide = {**guide, 'compact_spacing': True} if layout == 'ats_classic' else guide
            generator.generate(resume, profile, path, layout_guide, template_name=layout)
            pdf_time = round(time.monotonic() - rendering, 3)
            ats_entries = []
            if layout == 'ats_classic':
                markup = generator.render_html(resume, profile, layout_guide, template_name=layout)
                ats_entries = [(head.h3.get_text(' ', strip=True), badge.get_text(' ', strip=True))
                               for head in BeautifulSoup(markup, 'html.parser').select('main .entry-head')
                               if head.h3 and (badge := head.find('span'))]
            pages = verify_files(html, path, ats_entries=ats_entries)
            subprocess.run(['pdftoppm', '-scale-to', '900', '-png', str(path), str(path.with_suffix(''))], check=True)
            _generate_docx_local(resume, profile, path.with_suffix('.docx'), template_name=layout)
            assert Document(path.with_suffix('.docx')).paragraphs
            print(path.name, pages, 'pages;', len(resume.projects), 'projects;',
                  len(resume.core_skills), 'skills;', len(warnings), 'layout notes', flush=True)
            measurements.append(dict(role=role, layout=layout, pages=pages, pdf_seconds=pdf_time,
                                     editorial_warnings=editorial_issues(resume, profile),
                                     summary=resume.professional_summary,
                                     omitted_skills=[s for s in checked.resume.core_skills if s not in resume.core_skills],
                                     retained_skills=resume.core_skills, layout_notes=warnings,
                                     skills=len(resume.core_skills), projects=len(resume.projects)))
        measurements[-1]['total_pair_seconds'] = round(time.monotonic() - started, 3)
    (args.output / 'measurements.json').write_text(json.dumps(measurements, indent=2))


if __name__ == '__main__':
    main()
