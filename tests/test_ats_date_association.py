from app.services.pdf_date_audit import audit_date_association

PAIRS = [
    ('Support Engineer · Example', 'Apr 2021 – May 2022'),
    ('Bachelor of Engineering · Example University', '2022'),
]


def test_dates_can_repeat_when_attached_to_the_correct_entries():
    assert audit_date_association(
        'Support Engineer · Example – Apr 2021 – May 2022\n'
        '\fBachelor of Engineering · Example\nUniversity · 2022\n(GDPR).', PAIRS) == []


def test_orphaned_or_swapped_dates_are_not_accepted():
    assert audit_date_association(
        'Support Engineer · Example Apr 2021 – May 2022\n'
        'Bachelor of Engineering · Example University\n(GDPR).\n2022', PAIRS) == [2]
    assert audit_date_association(
        'Support Engineer · Example 2022\n'
        'Bachelor of Engineering · Example University Apr 2021 – May 2022', PAIRS) == [1, 2]
