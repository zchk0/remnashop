from app.modules.legal.di import get_legal_providers
from app.modules.legal.document_texts import LegalDocumentTexts
from app.modules.legal.dto import (
    AcceptLegalDocumentsDto,
    CreateLegalAcceptanceDto,
    GetPendingLegalDocumentsDto,
    LegalRevisionDto,
    PendingLegalDocumentsDto,
)
from app.modules.legal.recorder import LegalAcceptanceRecorder
from app.modules.legal.repository import LegalRepository
from app.modules.legal.usecases import (
    AcceptLegalDocumentsUseCase,
    GetPendingLegalDocumentsUseCase,
    ListVisibleLegalDocumentsUseCase,
)

__all__ = [
    "AcceptLegalDocumentsDto",
    "AcceptLegalDocumentsUseCase",
    "CreateLegalAcceptanceDto",
    "GetPendingLegalDocumentsDto",
    "GetPendingLegalDocumentsUseCase",
    "LegalAcceptanceRecorder",
    "LegalDocumentTexts",
    "LegalRepository",
    "LegalRevisionDto",
    "ListVisibleLegalDocumentsUseCase",
    "PendingLegalDocumentsDto",
    "get_legal_providers",
]
