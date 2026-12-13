"""Utilidades de rede: descobre os endereços pelos quais OUTRAS estações acessam o sistema."""
from __future__ import annotations

import socket


def ips_locais() -> list[str]:
    """IPv4 do computador na rede local (ignora 127.x e endereços de auto-configuração 169.254.x)."""
    ips: list[str] = []
    try:  # IP da interface que sai para a rede (não envia nada de fato)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        ips += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    vistos: list[str] = []
    for ip in ips:
        if ip and not ip.startswith(("127.", "169.254.", "0.")) and ip not in vistos:
            vistos.append(ip)
    return vistos


def enderecos(porta: int) -> list[tuple[str, str]]:
    """Lista (url, descrição) para mostrar ao usuário."""
    out = [(f"http://{ip}:{porta}", "Use o IP em qualquer estação da mesma rede") for ip in ips_locais()]
    try:
        nome = socket.gethostname()
        if nome:
            out.append((f"http://{nome}:{porta}", "Pelo nome do computador (funciona na maioria das redes Windows)"))
    except OSError:
        pass
    return out
