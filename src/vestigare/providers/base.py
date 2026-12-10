from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class DownloadResult:
    success: bool
    content: Optional[bytes] = None
    source: str = ""
    metadata: dict = field(default_factory=dict)
    url: Optional[str] = None
    error: Optional[str] = None


class BaseSource(ABC):
    name: str = "base"
    priority: int = 100

    @abstractmethod
    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        ...
