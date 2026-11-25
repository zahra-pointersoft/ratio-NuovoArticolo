"""Old name of the "extract articolo quotidiano" service, kept so existing imports keep working."""
from .articolo_quotidiano import ArticoloQuotidiano as DocxArticle  # noqa: F401
from .articolo_quotidiano import extract_articolo_quotidiano as extract_docx  # noqa: F401
from .articolo_quotidiano import main, make_alias, to_entities  # noqa: F401
