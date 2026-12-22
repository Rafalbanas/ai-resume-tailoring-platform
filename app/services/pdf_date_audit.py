"""Verify that each ATS entry title is followed by its own date."""
import re
import unicodedata


def audit_date_association(text, pairs):
    """Return one-based indexes of entries missing their adjacent date."""
    def words(value):
        return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', value).casefold()))

    stream = ' ' + words(text) + ' '
    cursor = 0
    missing = []
    for index, (header, date) in enumerate(pairs, 1):
        normalized_header = words(header)
        if not normalized_header:
            missing.append(index)
            continue
        location = stream.find(' ' + normalized_header + ' ', cursor)
        if location < 0:
            missing.append(index)
            continue
        cursor = location + len(normalized_header) + 1
        normalized_date = words(date)
        if normalized_date and not stream.startswith(' ' + normalized_date + ' ', cursor):
            missing.append(index)
        elif normalized_date:
            cursor += len(normalized_date) + 1
    return missing
