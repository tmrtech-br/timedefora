"""Identificador efêmero da execução, compartilhado entre heartbeat e sinais."""
import uuid

BOOT_ID = str(uuid.uuid4())
