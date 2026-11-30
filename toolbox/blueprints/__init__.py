"""API 蓝图集合。"""

from .convert import bp as convert_bp
from .documents import bp as documents_bp
from .images import bp as images_bp
from .media import bp as media_bp
from .pages import bp as pages_bp
from .pdf import bp as pdf_bp
from .text_tools import bp as text_tools_bp
from .transcribe import bp as transcribe_bp

BLUEPRINTS = [
    pages_bp,
    transcribe_bp,
    convert_bp,
    documents_bp,
    pdf_bp,
    images_bp,
    text_tools_bp,
    media_bp,
]

__all__ = ["BLUEPRINTS"]
