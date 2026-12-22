import re

_AI = re.compile(r'\b(?:AI|ChatGPT|artificial intelligence|generative AI|sztuczn\w+ inteligenc\w+)\b', re.I)
_LIMIT = re.compile(
    r"\b(?:(?:do not|don['’]t|must not|cannot|may not|never) use|no AI(?: tools?)? allowed|"
    r"not (?:permitted|allowed|accepted)|prohibited|forbidden|will disqualify|disqualification|"
    r"only (?:permitted|allowed)|must disclose|zabronion\w*|niedozwolon\w*|zakaz (?:używania|korzystania)|"
    r"nie (?:używaj|korzystaj)|dyskwalifik\w*)\b", re.I)


def ai_restrictions(text: str) -> list[str]:
    """Keep the original policy wording, separate from the capability inventory."""
    lines = (line.strip() for line in text.splitlines())
    return list(dict.fromkeys(line for line in lines if _AI.search(line) and _LIMIT.search(line)))
