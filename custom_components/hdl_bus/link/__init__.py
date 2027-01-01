"""The bus core on a real network: an asyncio UDP shell that feeds `bus` and executes its effects."""
from .shell import BusLink, LinkSettings, choose_gateway

__all__ = ["BusLink", "LinkSettings", "choose_gateway"]
