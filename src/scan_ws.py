"""Digitaliza pela rede falando direto com a impressora (WS-Scan), sem driver: pede folha por folha até o
alimentador esvaziar. Uso: python scan_ws.py <saida.jpg> [--dpi 200] [--alimentador] [--max N] | --teste
Mesma saída do escanear_pagina.ps1: uma linha "OK <arquivo>" por página. Códigos: 2 impressora não responde,
3 alimentador vazio, 4 falha. Só digitaliza; não envia nada."""
import argparse, json, os, re, socket, sys, time, uuid
from xml.sax.saxutils import escape

import requests

AQUI = os.path.dirname(os.path.abspath(__file__))
NS = "http://schemas.microsoft.com/windows/2006/08/wdp/scan"
PAUSA = 5  # segundos entre tentativas quando a impressora está ocupada


def endereco(resolver=socket.gethostbyname):
    """Acha a impressora pelo nome de rede (o IP muda, o nome não); sem resolver o nome, usa o último IP conhecido."""
    cfg = {"nome": "BRNB422006A9488", "ip": "192.168.1.206"}
    try:
        with open(os.path.join(AQUI, "scan_ws.json"), encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    try:
        ip = resolver(cfg["nome"])
    except OSError:
        ip = cfg["ip"]
    return f"http://{ip}:80/WebServices/ScannerService"


class Falha(Exception):
    pass


def chamar(sessao, url, acao, corpo, espera=30):
    xml = (f'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
           f'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:sca="{NS}"><soap:Header>'
           f'<wsa:To>{url}</wsa:To><wsa:Action>{NS}/{acao}</wsa:Action><wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>'
           f'<wsa:ReplyTo><wsa:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:Address></wsa:ReplyTo>'
           f'</soap:Header><soap:Body>{corpo}</soap:Body></soap:Envelope>')
    r = sessao.post(url, data=xml.encode(), timeout=(8, espera),
                    headers={"Content-Type": "application/soap+xml; charset=utf-8"})
    if r.status_code != 200:
        raise Falha(motivo(r.content) or f"HTTP {r.status_code}")
    return r.content


def motivo(resposta):
    t = resposta.decode("utf-8", "replace")
    codigos = re.findall(r"<(?:[\w-]+:)?Value[^>]*>\s*(?:[\w-]+:)?(\w+)\s*<", t)
    texto = re.findall(r"<(?:[\w-]+:)?Text[^>]*>([^<]*)<", t)
    return " ".join(codigos[1:] + texto).strip()


def campo(resposta, nome):
    m = re.search(rf"<(?:\w+:)?{nome}[^>]*>([^<]+)<", resposta.decode("utf-8", "replace"))
    return m.group(1).strip() if m else None


def extrair_jpeg(resposta):
    ini = resposta.find(b"\xff\xd8\xff")
    fim = resposta.rfind(b"\xff\xd9")
    return resposta[ini:fim + 2] if 0 <= ini < fim else None


def pedido(dpi, alimentador):
    return (f"<sca:CreateScanJobRequest><sca:ScanTicket><sca:JobDescription><sca:JobName>obra</sca:JobName>"
            f"<sca:JobOriginatingUserName>obra</sca:JobOriginatingUserName></sca:JobDescription><sca:DocumentParameters>"
            f"<sca:Format>jfif</sca:Format><sca:ImagesToTransfer>{0 if alimentador else 1}</sca:ImagesToTransfer>"
            f"<sca:InputSource>{'ADF' if alimentador else 'Platen'}</sca:InputSource><sca:MediaSides><sca:MediaFront>"
            f"<sca:ScanRegion><sca:ScanRegionXOffset>0</sca:ScanRegionXOffset><sca:ScanRegionYOffset>0</sca:ScanRegionYOffset>"
            f"<sca:ScanRegionWidth>8268</sca:ScanRegionWidth><sca:ScanRegionHeight>11693</sca:ScanRegionHeight></sca:ScanRegion>"
            f"<sca:ColorProcessing>Grayscale8</sca:ColorProcessing><sca:Resolution><sca:Width>{dpi}</sca:Width>"
            f"<sca:Height>{dpi}</sca:Height></sca:Resolution></sca:MediaFront></sca:MediaSides></sca:DocumentParameters>"
            f"</sca:ScanTicket></sca:CreateScanJobRequest>")


def digitalizar(saida, dpi=200, alimentador=False, maximo=0, sessao=None, url=None, avisar=print):
    sessao, url = sessao or requests.Session(), url or endereco()
    for tentativa in range(1, 9):  # logo depois de um trabalho a impressora recusa o próximo por alguns segundos
        try:
            r = chamar(sessao, url, "CreateScanJob", pedido(dpi, alimentador))
            break
        except requests.RequestException as e:
            raise ConnectionError(str(e)) from e
        except Falha as e:
            if "NotAcceptingJobs" not in str(e):
                raise
            if tentativa == 8:
                raise Falha("a impressora está ocupada; espere um minuto, confira o visor dela e tente de novo") from e
            time.sleep(PAUSA)
    job, ficha = campo(r, "JobId"), campo(r, "JobToken")
    if not job or not ficha:
        raise Falha("a impressora não abriu o trabalho de digitalização")
    base = re.sub(r"\.jpg$", "", saida, flags=re.I)
    paginas, acabou = [], False
    try:
        while True:
            corpo = (f"<sca:RetrieveImageRequest><sca:JobId>{escape(job)}</sca:JobId><sca:JobToken>{escape(ficha)}</sca:JobToken>"
                     f"<sca:DocumentDescription><sca:DocumentName>p{len(paginas) + 1}</sca:DocumentName></sca:DocumentDescription>"
                     f"</sca:RetrieveImageRequest>")
            try:
                r = chamar(sessao, url, "RetrieveImage", corpo, espera=120)
            except Falha as e:
                if "NoImagesAvailable" in str(e):
                    acabou = True
                    break
                if paginas:
                    avisar(f"AVISO Parou depois de {len(paginas)} página(s): {e}")
                    break
                raise
            img = extrair_jpeg(r)
            if not img:
                raise Falha("resposta sem imagem")
            arquivo = f"{base}_{len(paginas) + 1:02d}.jpg" if alimentador else saida
            with open(arquivo, "wb") as f:
                f.write(img)
            paginas.append(arquivo)
            avisar(f"OK {arquivo}")
            if not alimentador:
                break
            if maximo and len(paginas) >= maximo:
                avisar(f"AVISO Limite de {maximo} páginas atingido; parei. Se ainda há folhas no alimentador, escaneie de novo só o que sobrou.")
                break
    finally:
        if alimentador and not acabou:
            try:
                chamar(sessao, url, "CancelJob", f"<sca:CancelJobRequest><sca:JobId>{escape(job)}</sca:JobId></sca:CancelJobRequest>")
            except (Falha, requests.RequestException):
                pass
    return paginas


def teste():
    import tempfile
    jpg = b"\xff\xd8\xff\xe0corpo\xff\xd9"

    class R:
        def __init__(self, c, s=200):
            self.content, self.status_code = c, s

    class Falsa:
        def __init__(self, folhas):
            self.folhas, self.acoes = folhas, []

        def post(self, url, data, **k):
            acao = re.search(rb"/scan/(\w+)</wsa:Action>", data).group(1).decode()
            self.acoes.append(acao)
            if acao == "CreateScanJob":
                return R(b"<s:JobId>7</s:JobId><s:JobToken>abc</s:JobToken>")
            if acao == "RetrieveImage" and self.folhas:
                self.folhas -= 1
                return R(b"--b\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n--b--")
            if acao == "RetrieveImage":
                # resposta real da DCP-1610NW (prefixo com hífen)
                return R(b"<SOAP-ENV:Value>SOAP-ENV:Sender</SOAP-ENV:Value><SOAP-ENV:Subcode><SOAP-ENV:Value>"
                         b"wscn:ClientErrorNoImagesAvailable</SOAP-ENV:Value>", 400)
            return R(b"")

    with tempfile.TemporaryDirectory() as d:
        s = os.path.join(d, "p.jpg")
        mudo = lambda *_: None
        tres = digitalizar(s, alimentador=True, sessao=Falsa(3), url="x", avisar=mudo)
        assert [os.path.basename(p) for p in tres] == ["p_01.jpg", "p_02.jpg", "p_03.jpg"]
        assert open(tres[0], "rb").read() == jpg
        avisos = []
        assert len(digitalizar(s, alimentador=True, sessao=Falsa(4), url="x", avisar=avisos.append)) == 4
        assert not [x for x in avisos if x.startswith("AVISO")], avisos
        assert digitalizar(s, alimentador=True, sessao=Falsa(0), url="x", avisar=mudo) == []
        f = Falsa(5)
        assert len(digitalizar(s, alimentador=True, maximo=2, sessao=f, url="x", avisar=mudo)) == 2 and f.acoes[-1] == "CancelJob"
        assert digitalizar(s, sessao=Falsa(1), url="x", avisar=mudo) == [s]

    def sem_nome(_):
        raise OSError("sem nome")

    assert "//10.0.0.9:" in endereco(lambda _: "10.0.0.9")
    assert endereco(sem_nome).startswith("http://")
    print("AUDITORIA OK")


def main():
    for fluxo in (sys.stdout, sys.stderr):
        fluxo.reconfigure(encoding="oem" if os.name == "nt" else "utf-8", errors="replace")
    a = argparse.ArgumentParser()
    a.add_argument("saida", nargs="?")
    a.add_argument("--dpi", type=int, default=200)
    a.add_argument("--alimentador", action="store_true")
    a.add_argument("--max", type=int, default=0)
    a.add_argument("--teste", action="store_true")
    o = a.parse_args()
    if o.teste:
        return teste()
    if not o.saida:
        a.error("informe o arquivo de saída")
    try:
        paginas = digitalizar(o.saida, o.dpi, o.alimentador, o.max, avisar=lambda t: print(t, flush=True))
    except ConnectionError as e:
        print(f"Impressora não responde pela rede: {e}", file=sys.stderr)
        sys.exit(2)
    except (Falha, requests.RequestException, OSError) as e:
        print(f"Falha na digitalização: {e}", file=sys.stderr)
        sys.exit(4)
    if not paginas:
        print("Alimentador vazio: coloque as folhas no alimentador (face para cima) e tente de novo.", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
