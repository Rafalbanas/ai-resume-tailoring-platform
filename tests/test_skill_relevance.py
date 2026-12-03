from app.services.job_sections import SourceUnit, extract_sections
from app.services.skill_relevance import calculate_skill_relevance


def test_sql_vs_sqlite_not_matching():
    # Test that SQL does not match SQLite (partial match prevention)
    # Quote: "We use SQLite for the database."
    # Alias: "SQL"
    # SQLite is one token, SQL is another.
    text = "REQUIREMENTS:\nWe use SQLite for the database."
    units, _ = extract_sections(text)
    # Ensure mandatory category for score
    for u in units:
        u.category = 'mandatory'

    # SQL != SQLite
    assert calculate_skill_relevance(['SQL'], units) == 0

def test_multi_word_alias_matching():
    # Test that a multi-word alias 'Python programming' matches
    # Quote: "I love Python programming."
    # Alias: "Python programming"
    text = "REQUIREMENTS:\nI love Python programming."
    units, _ = extract_sections(text)
    for u in units:
        u.category = 'mandatory'

    assert calculate_skill_relevance(['Python programming'], units) == 3

def test_case_insensitive_matching():
    # Test case insensitivity and +/# preservation
    # Quote: "EXPERIENCE WITH C++ AND JAVA"
    # Alias: "c++"
    text = "REQUIREMENTS:\nEXPERIENCE WITH C++ AND JAVA"
    units, _ = extract_sections(text)
    for u in units:
        u.category = 'mandatory'

    assert calculate_skill_relevance(['c++'], units) == 3

def test_scoring_logic():
    # Test different scores for different categories
    # We manually create units to test the scoring logic accurately
    u_mandatory = SourceUnit(
        name="Mandatory skill", quote="Mandatory skill", category="mandatory",
        basis="basis", section="sec", group="grp"
    )
    u_preferred = SourceUnit(
        name="Preferred skill", quote="Preferred skill", category="preferred",
        basis="basis", section="sec", group="grp"
    )
    u_responsibility = SourceUnit(
        name="Responsibility skill", quote="Responsibility skill", category="responsibility",
        basis="basis", section="sec", group="grp"
    )
    u_other = SourceUnit(
        name="Other skill", quote="Other skill", category="other",
        basis="basis", section="sec", group="grp"
    )

    units = [u_mandatory, u_preferred, u_responsibility, u_other]

    # Mandatory should return 3
    assert calculate_skill_relevance(['Mandatory skill'], units) == 3
    # Preferred should return 2
    assert calculate_skill_relevance(['Preferred skill'], units) == 2
    # Responsibility should return 1
    assert calculate_skill_relevance(['Responsibility skill'], units) == 1
    # Other should return 0
    assert calculate_skill_relevance(['Other skill'], units) == 0

def test_no_match_returns_zero():
    # Test no match
    units = [SourceUnit(
        name="U", quote="A totally different skill", category="mandatory",
        basis="basis", section="sec", group="grp"
    )]
    assert calculate_skill_relevance(['Hidden Skill'], units) == 0


def test_polish_word_does_not_contain_ci_token():
    units, _ = extract_sections("Responsibilities:\nPrzygotowywanie raportów dotyczących jakości usług.")
    assert calculate_skill_relevance(['CI/CD', 'CI'], units) == 0


def test_polish_for_example_is_not_numpy_alias():
    units, _ = extract_sections("Nice to have:\nZnajomość systemów monitorowania, np. Zabbix.")
    assert calculate_skill_relevance(['NumPy', 'np'], units) == 0
    numpy, _ = extract_sections("Requirements:\nExperience with NumPy and np.ndarray.")
    assert calculate_skill_relevance(['NumPy', 'np'], numpy) == 3


def test_qualified_profile_labels_keep_their_relevance_without_upgrading_level():
    units, _ = extract_sections("Requirements:\nLinux, Bash and Python. REST API integration.")
    for label in ('Basic Linux', 'Bash (basic)', 'Basic academic Python knowledge', 'REST API integration'):
        assert calculate_skill_relevance([label], units) == 3
    assert calculate_skill_relevance(['Advanced Java'], units) == 0


def test_optional_detail_in_full_quote_does_not_become_mandatory():
    units, _ = extract_sections("Requirements:\nExperience with Python (Docker is a plus).")
    assert calculate_skill_relevance(['Python'], units) == 3
    assert calculate_skill_relevance(['Docker'], units) == 2


def test_sql_dialect_is_relevant_without_confusing_sqlite():
    units, _ = extract_sections("Responsibilities:\nAnaliza logów aplikacji oraz zapytania SQL.")
    assert calculate_skill_relevance(['MS SQL', 'SQL Server'], units) == 1
    assert calculate_skill_relevance(['T-SQL'], units) == 1
    assert calculate_skill_relevance(['SQLite', 'embedded SQL'], units) == 0
    assert calculate_skill_relevance(['SQLite'], units) == 0


def test_polish_sections_assign_priorities_without_company_rules():
    units, _ = extract_sections(
        "Twój zakres obowiązków:\nAnaliza logów aplikacji i diagnozowanie problemów.\n"
        "Umiejętności, których oczekujemy od kandydatów:\nZnajomość Zabbix.\n"
        "Będziemy zadowoleni, jeżeli posiadasz:\nZnajomość systemu operacyjnego Linux."
    )
    assert calculate_skill_relevance(['Zabbix'], units) == 3
    assert calculate_skill_relevance(['Linux'], units) == 2
    assert calculate_skill_relevance(['Application log analysis'], units) == 1
    assert calculate_skill_relevance(['Troubleshooting'], units) == 1
