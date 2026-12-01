from fastcrud import FastCRUD

from ..models.briefing_correction import BriefingCorrection
from ..schemas.briefing_correction import (
    BriefingCorrectionCreateInternal,
    BriefingCorrectionDelete,
    BriefingCorrectionRead,
    BriefingCorrectionUpdate,
)

CRUDBriefingCorrection = FastCRUD[
    BriefingCorrection,
    BriefingCorrectionCreateInternal,
    BriefingCorrectionUpdate,
    BriefingCorrectionUpdate,
    BriefingCorrectionDelete,
    BriefingCorrectionRead,
]
crud_briefing_corrections = CRUDBriefingCorrection(BriefingCorrection)
