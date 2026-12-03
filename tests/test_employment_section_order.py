import pytest

from app.models.candidate import CandidateProfile
from app.models.job import JobRequest
from app.services.fact_validator import FactValidator


@pytest.mark.parametrize('profile_data, job_data, expected_order', [
    # Case 1: Experience score >= Project score. Experience first.
    (
        {
            'personal': {'name': 'Jan Test', 'email': 'jan@example.com'},
            'experience': [
                {
                    'title': 'Lead',
                    'company': 'TechCorp',
                    'start': '2020-01-01',
                    'end': '2022-01-01',
                    'facts': ['Led team of 5.', 'Managed projects.', 'Developed a comprehensive HR tool system.']
                }
            ],
            'projects': [
                {'name': 'Internal Tool', 'description': 'Built an internal tool for HR.'}
            ]
        },
        {
            'company': 'Startup',
            'role': 'Engineer',
            'job_description': 'Looking for experience with HR tools and system architecture.'
        },
        ['experience', 'projects']
    ),
    # Case 2: Clear superiority of Project score. Projects first.
    # Experience score = 0. Project score > 3.
    (
        {
            'personal': {'name': 'Jan Test', 'email': 'jan@example.com'},
            'experience': [],
            'projects': [
                {'name': 'Project Alpha', 'description': 'Full-scale deployment of AI system with high-performance backend.'}
            ]
        },
        {
            'company': 'Startup',
            'role': 'Project Lead',
            'job_description': 'Need someone with AI deployment experience. Projects are a top priority and must involve complex system scaling.'
        },
        ['projects', 'experience']
    ),
    # Case 3: Employment/Professional Required protection.
    # Even if Project score > Experience score, Experience stays first because of professional focus.
    (
        {
            'personal': {'name': 'Jan Test', 'email': 'jan@example.com'},
            'experience': [
                {
                    'title': 'Junior',
                    'company': 'SoftCo',
                    'start': '2023-01-01',
                    'end': '2024-01-01',
                    'facts': ['Maintained codebase.']
                },
            ],
            'projects': [
                {'name': 'Project Omega', 'description': 'Full-scale deployment of AI system with high-performance backend.'}
            ]
        },
        {
            'company': 'Consulting',
            'role': 'Software Engineer',
            'job_description': 'Mandatory: Minimum 2 years of professional experience. This is a high-seniority role.'
        },
        ['experience', 'projects']
    ),
    # Case 4: No Projects/Experience. Experience first.
    (
        {
            'personal': {'name': 'Jan Test', 'email': 'jan@example.com'},
            'experience': [],
            'projects': []
        },
        {
            'company': 'Startup',
            'role': 'Junior',
            'job_description': 'Looking for any background in related fields or volunteer work.'
        },
        ['experience', 'projects']
    )
])
def test_section_ordering_logic(profile_data, job_data, expected_order):
    profile = CandidateProfile(**profile_data)
    job = JobRequest(**job_data)
    validator = FactValidator(profile)

    actual_order = validator._section_order(job)

    idx_exp = actual_order.index('experience')
    idx_proj = actual_order.index('projects')

    if expected_order == ['experience', 'projects']:
        assert idx_exp < idx_proj
    else:
        assert idx_proj < idx_exp
