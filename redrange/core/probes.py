"""Ag olcumleri — hepsi ZARARSIZ, salt-okunur kontrollerdir.

Burada komut calistirma, kimlik denemesi veya payload gonderme YOKTUR.
Tek yaptigimiz "su portta biri dinliyor mu" sorusunu sormak; tipki `nmap -p`
ya da bir saglik kontrolu (health check) gibi.
"""
from __future__ import annotations

import socket
from enum import Enum
from typing import Iterable


class PortState(str, Enum):
    OPEN = "open"            # biri dinliyor
    CLOSED = "closed"        # makine cevap verdi: "bu portta kimse yok" (RST)
    NO_ANSWER = "no_answer"  # cevap yok: makine kapali, ag kopuk ya da DROP


def port_state(host: str, port: int, timeout: float = 2.0) -> PortState:
    """Portu yoklar; 'kapali' ile 'cevap yok' durumlarini AYIRIR.

    Ikisini tek False'ta toplamak, makineyi kapatan takima "zafiyeti kapatti"
    puani kazandirir.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect((host, port))
            return PortState.OPEN
        except ConnectionRefusedError:
            return PortState.CLOSED
        except OSError:      # zaman asimi, rota yok, isim cozulemedi
            return PortState.NO_ANSWER


def tcp_probe(host: str, port: int, timeout: float = 2.0) -> bool:
    """TCP baglanti kurulabiliyor mu?"""
    return port_state(host, port, timeout) is PortState.OPEN


def host_reachable(host: str, ports: Iterable[int], timeout: float = 2.0) -> bool:
    """Makine ayakta mi? Portlardan biri acik YA DA reddediyorsa evet.

    ICMP kullanmiyoruz: ping cogu zaman guvenlik duvarinda kapalidir.
    """
    return any(port_state(host, p, timeout) is not PortState.NO_ANSWER
               for p in dict.fromkeys(ports))
