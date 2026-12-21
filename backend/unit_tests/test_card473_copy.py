"""Card 473 (RV618): textos do guia da IA e de repasse sem oferecer conta bancária."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import ai_chat


def test_ai_chat_guide_informs_pix_only_and_mandatory_for_publishing():
    text = ai_chat.guide({})
    assert 'conta bancária' not in text.lower()
    assert 'chave Pix' in text
    assert 'obrigatória para publicar' in text
