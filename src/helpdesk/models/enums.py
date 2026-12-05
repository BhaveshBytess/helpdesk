from enum import StrEnum


class Language(StrEnum):
    EN = "en"
    HI = "hi"
    BN = "bn"


class LanguageForm(StrEnum):
    ENGLISH = "english"
    HINDI = "hindi"
    HINGLISH = "hinglish"
    BANGLA = "bangla"
    BANGLISH = "banglish"


class Script(StrEnum):
    LATIN = "latin"
    DEVANAGARI = "devanagari"
    BENGALI = "bengali"
    MIXED = "mixed"


class Category(StrEnum):
    BILLING = "billing"
    TECHNICAL = "technical"
    SECURITY = "security"
    ACCOUNT = "account"
    OTHER = "other"


class Urgency(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TicketStatus(StrEnum):
    OPEN = "open"
    PENDING = "pending"
    RESOLVED = "resolved"
    CLOSED = "closed"


class IntakeSource(StrEnum):
    WEB = "web"
    JSON_IMPORT = "json_import"
    SAMPLE = "sample"


class MessageType(StrEnum):
    CUSTOMER = "customer"
    REPLY = "reply"
    INTERNAL_NOTE = "internal_note"
