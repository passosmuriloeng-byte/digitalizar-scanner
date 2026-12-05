"""Digitalizar: programa de um arquivo só para usar a impressora da obra pela rede (usa o scan_ws.py).
Alimentador ou vidro, mostra as páginas, deixa girar/remover e salva um PDF. Só digitaliza; não envia nada.
Testes: --teste <log> (simulado) · --real <saida.pdf> <log> (1 página do vidro) · --foto <tela.png> <log> (tela de exemplo)."""
import ctypes, io, json, os, re, struct, sys, tempfile, threading
from datetime import datetime
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageTk

import scan_ws

CONFIG = Path(os.environ.get("APPDATA", Path.home())) / "Digitalizar" / "config.json"
PADRAO = Path.home() / "Documents" / "Digitalizações"
FUNDO, PAINEL, CARTAO, REALCE, BORDA = "#0E1016", "#161A23", "#222836", "#2D3548", "#2A3142"
TEXTO, FRACO, AZUL, AZUL2, VERDE, VERDE2, VERMELHO = "#E9ECF4", "#8C95AA", "#3B7BF6", "#5B93FF", "#1FA855", "#27C466", "#E5484D"
ICONE = {"scan": "", "mais": "", "esq": "", "dir": "", "lixo": "", "salvar": "",
         "pasta": "", "abrir": "", "antes": "", "depois": ""}


def ler_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def gravar_config(c):
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def medidas(jpg):
    """(largura, altura, componentes) do JPEG."""
    i = 2
    while i < len(jpg) - 9:
        if jpg[i] != 0xFF:
            i += 1
            continue
        m = jpg[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            alt, larg, comp = struct.unpack(">HHB", jpg[i + 5:i + 10])
            return larg, alt, comp
        if m == 0xFF or 0xD0 <= m <= 0xD9 or m == 0x01:
            i += 1 if m == 0xFF else 2
            continue
        i += 2 + struct.unpack(">H", jpg[i + 2:i + 4])[0]
    raise ValueError("imagem inválida")


def fazer_pdf(imagens, destino, dpi, giros=None):
    """PDF com um JPEG por página, sem recomprimir. dpi: número ou lista; giros: graus no sentido horário."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>"}
    paginas = []
    for n, jpg in enumerate(imagens):
        p, c, x = 3 + 3 * n, 4 + 3 * n, 5 + 3 * n
        larg, alt, comp = medidas(jpg)
        q = dpi[n] if isinstance(dpi, (list, tuple)) else dpi
        w, h = larg * 72 / q, alt * 72 / q
        desenho = f"q {w:.2f} 0 0 {h:.2f} 0 0 cm /I Do Q".encode()
        objs[p] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.2f} {h:.2f}] /Rotate {(giros[n] if giros else 0) % 360} "
                   f"/Contents {c} 0 R /Resources << /XObject << /I {x} 0 R >> >> >>").encode()
        objs[c] = b"<< /Length %d >>\nstream\n" % len(desenho) + desenho + b"\nendstream"
        cor = "/DeviceGray" if comp == 1 else "/DeviceRGB"
        objs[x] = (f"<< /Type /XObject /Subtype /Image /Width {larg} /Height {alt} /ColorSpace {cor} "
                   f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpg)} >>\nstream\n").encode() + jpg + b"\nendstream"
        paginas.append(f"{p} 0 R")
    objs[2] = f"<< /Type /Pages /Count {len(paginas)} /Kids [{' '.join(paginas)}] >>".encode()
    saida, posicoes = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for k in sorted(objs):
        posicoes.append(len(saida))
        saida += b"%d 0 obj\n" % k + objs[k] + b"\nendobj\n"
    inicio = len(saida)
    saida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    saida += b"".join(b"%010d 00000 n \n" % p for p in posicoes)
    saida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, inicio)
    Path(destino).write_bytes(saida)


def caminho_livre(pasta, nome):
    """Nome de arquivo válido que não sobrescreve nada."""
    nome = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", nome).strip(" .")
    nome = re.sub(r"\.pdf$", "", nome, flags=re.I)[:140] or f"Digitalizacao_{datetime.now():%Y-%m-%d_%H%M%S}"
    arq, n = Path(pasta) / f"{nome}.pdf", 2
    while arq.exists():
        arq, n = Path(pasta) / f"{nome} ({n}).pdf", n + 1
    return arq


def url_da(impressora):
    impressora = impressora.strip()
    return f"http://{impressora}:80/WebServices/ScannerService" if impressora else scan_ws.endereco()


def estado_impressora(url):
    r = scan_ws.chamar(requests.Session(), url, "GetScannerElements",
                       "<sca:GetScannerElementsRequest><sca:RequestedElements><sca:Name>sca:ScannerStatus</sca:Name>"
                       "</sca:RequestedElements></sca:GetScannerElementsRequest>", espera=8)
    return scan_ws.campo(r, "ScannerState") or "?"


def coletar(url, alimentador, dpi, progresso=lambda jpg: None, sessao=None):
    """Digitaliza e devolve (lista de JPEGs, avisos). Se parar no meio, devolve o que já saiu."""
    imagens, avisos = [], []
    with tempfile.TemporaryDirectory() as d:
        def avisar(t):
            if t.startswith("OK "):
                imagens.append(Path(t[3:]).read_bytes())
                progresso(imagens[-1])
            else:
                avisos.append(t.replace("AVISO ", ""))
        try:
            scan_ws.digitalizar(os.path.join(d, "p.jpg"), dpi, alimentador, sessao=sessao, url=url, avisar=avisar)
        except (scan_ws.Falha, requests.RequestException) as e:
            if not imagens:
                raise
            avisos.append(f"A digitalização parou depois de {len(imagens)} página(s): {e}")
    return imagens, avisos


# ───────────────────────── tela ─────────────────────────
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox


def retangulo(w, h, raio, cor, fundo, borda=None):
    k = 4
    im = Image.new("RGB", (w * k, h * k), fundo)
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * k - 1, h * k - 1), raio * k, fill=cor,
                                         outline=borda, width=k if borda else 0)
    return im.resize((w, h), Image.LANCZOS)


class Botao(tk.Canvas):
    def __init__(self, mestre, app, texto, comando, w, h=40, icone=None, cor=CARTAO, hover=REALCE, fundo=PAINEL, tam=13):
        s = app.s
        self.w, self.h, self.s = int(w * s), int(h * s), s
        super().__init__(mestre, width=self.w, height=self.h, bg=fundo, highlightthickness=0, bd=0, cursor="hand2")
        self.texto, self.icone, self.comando, self.cor, self.hover, self.fundo = texto, icone, comando, cor, hover, fundo
        self.fonte = tkfont.Font(family="Segoe UI Semibold", size=-int(tam * s))
        self.fonte_i = tkfont.Font(family="Segoe MDL2 Assets", size=-int((tam + 2) * s))
        self.ativo, self.sobre, self.cache = True, False, {}
        self.bind("<Enter>", lambda e: self._passar(True))
        self.bind("<Leave>", lambda e: self._passar(False))
        self.bind("<ButtonRelease-1>", self._clicar)
        self.desenhar()

    def _passar(self, v):
        self.sobre = v
        self.desenhar()

    def _clicar(self, e):
        if self.ativo and 0 <= e.x <= self.w and 0 <= e.y <= self.h:
            self.comando()

    def mudar(self, texto=None, icone=None, cor=None, hover=None, ativo=None):
        self.texto = self.texto if texto is None else texto
        self.icone = self.icone if icone is None else icone
        self.cor, self.hover = cor or self.cor, hover or self.hover
        if ativo is not None:
            self.ativo = ativo
            self.config(cursor="hand2" if ativo else "arrow")
        self.desenhar()

    def desenhar(self):
        cor = CARTAO if not self.ativo else self.hover if self.sobre else self.cor
        if cor not in self.cache:
            self.cache[cor] = ImageTk.PhotoImage(retangulo(self.w, self.h, int(10 * self.s), cor, self.fundo))
        self.delete("all")
        self.create_image(0, 0, image=self.cache[cor], anchor="nw")
        tinta = "#FFFFFF" if self.ativo else "#5B6478"
        li = self.fonte_i.measure(ICONE[self.icone]) if self.icone else 0
        lt = self.fonte.measure(self.texto) if self.texto else 0
        vao = int(8 * self.s) if li and lt else 0
        x, y = (self.w - li - lt - vao) // 2, self.h // 2
        if li:
            self.create_text(x, y, text=ICONE[self.icone], font=self.fonte_i, fill=tinta, anchor="w")
        if lt:
            self.create_text(x + li + vao, y, text=self.texto, font=self.fonte, fill=tinta, anchor="w")


class App:
    def __init__(self, t):
        self.t = t
        self.s = max(1.0, t.winfo_fpixels("1i") / 96)
        cfg = ler_config()
        self.alimentador = cfg.get("alimentador", True)
        self.dpi = cfg.get("dpi", 200)
        self.pasta = cfg.get("pasta", str(PADRAO))
        self.paginas, self.atual, self.ocupado, self.ultimo, self.fase = [], 0, False, None, 0
        self.grande, self.minis = None, []
        s = self.s
        t.title("Digitalizar")
        t.configure(bg=FUNDO)
        w, h = min(int(1120 * s), t.winfo_screenwidth() - 40), min(int(740 * s), t.winfo_screenheight() - 90)
        t.geometry(f"{w}x{h}+{max(0, (t.winfo_screenwidth() - w) // 2)}+{max(0, (t.winfo_screenheight() - h) // 3)}")
        t.minsize(int(900 * s), min(int(620 * s), h))
        self._lateral(cfg)
        self._area()
        t.protocol("WM_DELETE_WINDOW", self.fechar)
        t.bind("<Left>", lambda e: self._tecla(e, -1))
        t.bind("<Right>", lambda e: self._tecla(e, 1))
        t.bind("<Control-s>", lambda e: self.salvar())
        self.atualizar()

    def f(self, tam, forte=False):
        return ("Segoe UI Semibold" if forte else "Segoe UI", -int(tam * self.s))

    def px(self, v):
        return int(v * self.s)

    def rotulo(self, mestre, texto, tam=12, cor=FRACO, forte=False, **k):
        return tk.Label(mestre, text=texto, font=self.f(tam, forte), fg=cor, bg=mestre["bg"], **k)

    def campo(self, mestre, var, **k):
        return tk.Entry(mestre, textvariable=var, font=self.f(13), bg=CARTAO, fg=TEXTO, insertbackground=TEXTO,
                        relief="flat", highlightthickness=1, highlightbackground=BORDA, highlightcolor=AZUL,
                        disabledbackground=PAINEL, **k)

    def _lateral(self, cfg):
        p = self.px
        l = tk.Frame(self.t, bg=PAINEL, width=p(300))
        l.pack(side="left", fill="y")
        l.pack_propagate(False)
        c = tk.Frame(l, bg=PAINEL)
        c.pack(fill="both", expand=True, padx=p(22), pady=p(20))
        self.rotulo(c, "Digitalizar", 26, TEXTO, True).pack(anchor="w")
        linha = tk.Frame(c, bg=PAINEL)
        linha.pack(anchor="w", pady=(p(4), p(18)))
        self.ponto = tk.Canvas(linha, width=p(10), height=p(10), bg=PAINEL, highlightthickness=0)
        self.ponto.pack(side="left", padx=(0, p(7)))
        self.conexao = self.rotulo(linha, "Procurando a impressora...", 12)
        self.conexao.pack(side="left")

        def grupo(titulo, opcoes, escolher):
            self.rotulo(c, titulo, 12).pack(anchor="w", pady=(p(6), p(6)))
            g = tk.Frame(c, bg=PAINEL)
            g.pack(anchor="w")
            larg = (256 - 8 * (len(opcoes) - 1)) // len(opcoes)
            botoes = []
            for i, (nome, valor) in enumerate(opcoes):
                b = Botao(g, self, nome, lambda v=valor: escolher(v), larg, 38)
                b.pack(side="left", padx=(0 if i == 0 else p(8), 0))
                botoes.append((b, valor))
            return botoes

        self.g_origem = grupo("ONDE ESTÁ O PAPEL", (("Alimentador", True), ("Vidro", False)), self.mudar_origem)
        self.g_dpi = grupo("QUALIDADE (DPI)", (("100", 100), ("200", 200), ("300", 300)), self.mudar_dpi)
        self.b_scan = Botao(c, self, "Digitalizar", self.iniciar, 256, 58, "scan", AZUL, AZUL2, tam=16)
        self.b_scan.pack(anchor="w", pady=(p(22), p(8)))
        self.dica = self.rotulo(c, "", 12, justify="left", wraplength=p(250))
        self.dica.pack(anchor="w")

        baixo = tk.Frame(c, bg=PAINEL)
        baixo.pack(side="bottom", fill="x")
        self.rotulo(baixo, "SALVAR EM", 12).pack(anchor="w")
        self.l_pasta = self.rotulo(baixo, "", 12, TEXTO, justify="left", wraplength=p(250))
        self.l_pasta.pack(anchor="w", pady=(p(2), p(8)))
        g = tk.Frame(baixo, bg=PAINEL)
        g.pack(anchor="w")
        Botao(g, self, "Escolher", self.escolher, 124, 34, "pasta", tam=12).pack(side="left")
        Botao(g, self, "Abrir", self.abrir_pasta, 124, 34, "abrir", tam=12).pack(side="left", padx=(p(8), 0))
        self.rotulo(baixo, "IMPRESSORA (vazio = automático)", 12).pack(anchor="w", pady=(p(14), p(4)))
        self.impressora = tk.StringVar(value=cfg.get("impressora", ""))
        e = self.campo(baixo, self.impressora)
        e.pack(fill="x", ipady=p(4))
        e.bind("<FocusOut>", lambda _: self.verificar())

    def _area(self):
        p = self.px
        a = tk.Frame(self.t, bg=FUNDO)
        a.pack(side="left", fill="both", expand=True)
        topo = tk.Frame(a, bg=FUNDO)
        topo.pack(fill="x", padx=p(18), pady=(p(16), p(8)))
        self.titulo = self.rotulo(topo, "", 16, TEXTO, True)
        self.titulo.pack(side="left")
        self.b_lixo = Botao(topo, self, "Remover", self.remover, 112, 36, "lixo", hover=VERMELHO, fundo=FUNDO, tam=12)
        self.b_dir = Botao(topo, self, "", lambda: self.girar(90), 44, 36, "dir", fundo=FUNDO)
        self.b_esq = Botao(topo, self, "", lambda: self.girar(-90), 44, 36, "esq", fundo=FUNDO)
        self.b_prox = Botao(topo, self, "", lambda: self.ir(1), 44, 36, "depois", fundo=FUNDO)
        self.b_ant = Botao(topo, self, "", lambda: self.ir(-1), 44, 36, "antes", fundo=FUNDO)
        for b, folga in ((self.b_lixo, 0), (self.b_dir, 8), (self.b_esq, 8), (self.b_prox, 24), (self.b_ant, 8)):
            b.pack(side="right", padx=(0, p(folga)))

        rodape = tk.Frame(a, bg=PAINEL)
        rodape.pack(side="bottom", fill="x")
        r = tk.Frame(rodape, bg=PAINEL)
        r.pack(fill="x", padx=p(18), pady=p(14))
        self.b_salvar = Botao(r, self, "Salvar PDF", self.salvar, 160, 44, "salvar", VERDE, VERDE2, tam=14)
        self.b_salvar.pack(side="right")
        self.b_descartar = Botao(r, self, "Descartar tudo", self.descartar, 130, 44, hover=VERMELHO, tam=12)
        self.b_descartar.pack(side="right", padx=(0, p(10)))
        self.b_abrir = Botao(r, self, "Abrir PDF", self.abrir_pdf, 130, 44, "abrir", AZUL, AZUL2, tam=12)
        self.rotulo(r, "Nome do arquivo", 12).pack(side="left", padx=(0, p(10)))
        self.nome = tk.StringVar()
        self.e_nome = self.campo(r, self.nome, width=12)
        self.e_nome.pack(side="left", fill="x", expand=True, ipady=p(7), padx=(0, p(14)))
        self.e_nome.bind("<Return>", lambda _: self.salvar())

        self.estado = self.rotulo(a, "", 12, anchor="w", justify="left")
        self.estado.pack(side="bottom", fill="x", padx=p(18), pady=(p(4), p(8)))
        self.tira = tk.Canvas(a, height=p(128), bg=FUNDO, highlightthickness=0)
        self.tira.pack(side="bottom", fill="x", padx=p(18))
        self.tira.bind("<Button-1>", self.clicar_tira)
        self.tira.bind("<MouseWheel>", lambda e: self.tira.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.barra = tk.Canvas(a, height=p(4), bg=FUNDO, highlightthickness=0)
        self.barra.pack(side="top", fill="x", padx=p(18))
        self.tela = tk.Canvas(a, bg=PAINEL, highlightthickness=1, highlightbackground=BORDA)
        self.tela.pack(fill="both", expand=True, padx=p(18), pady=p(8))
        self.tela.bind("<Configure>", lambda _: self.mostrar())

    # ── estado e desenho ──
    def atualizar(self, texto=None):
        n, livre = len(self.paginas), not self.ocupado
        for grupo, valor in ((self.g_origem, self.alimentador), (self.g_dpi, self.dpi)):
            for b, v in grupo:
                b.mudar(cor=AZUL if v == valor else CARTAO, hover=AZUL2 if v == valor else REALCE, ativo=livre)
        self.b_scan.mudar(texto="Digitalizando..." if self.ocupado else "Digitalizar mais" if n else "Digitalizar",
                          icone="mais" if n and livre else "scan", ativo=livre)
        self.dica.config(text="Coloque as folhas no alimentador, com a face para cima." if self.alimentador
                         else "Uma folha por vez. Troque a folha e clique de novo para somar páginas.")
        self.l_pasta.config(text=self.pasta)
        self.titulo.config(text=f"Página {self.atual + 1} de {n}" if n else "Visualização")
        for b in (self.b_lixo, self.b_dir, self.b_esq):
            b.mudar(ativo=bool(n) and livre)
        self.b_ant.mudar(ativo=self.atual > 0)
        self.b_prox.mudar(ativo=self.atual < n - 1)
        self.b_salvar.mudar(ativo=bool(n) and livre)
        self.b_descartar.mudar(ativo=bool(n) and livre)
        if self.ultimo and not n:
            self.b_abrir.pack(side="right", padx=(0, self.px(10)))
        else:
            self.b_abrir.pack_forget()
        if texto is not None:
            self.estado.config(text=texto, fg=FRACO)
        self.mostrar()
        self.desenhar_tira()

    def imagem(self, pg):
        if "img" not in pg:
            im = Image.open(io.BytesIO(pg["jpg"]))
            im.draft(None, (1200, 1700))
            im.load()
            pg["img"] = im.convert("RGB")
        return pg["img"].rotate(-pg["giro"], expand=True) if pg["giro"] % 360 else pg["img"]

    def mostrar(self):
        c, p = self.tela, self.px
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 50 or h < 50:
            return
        if not self.paginas:
            x, y = w // 2, h // 2 - p(40)
            c.create_rectangle(x - p(38), y - p(50), x + p(38), y + p(50), outline=REALCE, width=p(3))
            for i, larg in enumerate((50, 50, 38, 50, 28)):
                yy = y - p(30) + i * p(14)
                c.create_line(x - p(25), yy, x - p(25) + p(larg), yy, fill=REALCE, width=p(3), capstyle="round")
            self.linha_luz = (x, y)
            titulo = "Digitalizando..." if self.ocupado else "PDF salvo" if self.ultimo else "Nenhuma página ainda"
            sub = ("Não mexa nas folhas." if self.ocupado else self.ultimo.name if self.ultimo
                   else "Coloque o papel e clique em Digitalizar.")
            c.create_text(x, y + p(84), text=titulo, fill=TEXTO, font=self.f(17, True))
            c.create_text(x, y + p(112), text=sub, fill=FRACO, font=self.f(12), width=w - p(60), justify="center")
            return
        im = self.imagem(self.paginas[self.atual]).copy()
        im.thumbnail((w - p(36), h - p(36)), Image.LANCZOS)
        self.grande = ImageTk.PhotoImage(im)
        x, y = (w - im.width) // 2, (h - im.height) // 2
        c.create_rectangle(x + p(6), y + p(8), x + im.width + p(6), y + im.height + p(8), fill="#080A0E", outline="")
        c.create_image(x, y, image=self.grande, anchor="nw")

    def desenhar_tira(self):
        c, p = self.tira, self.px
        c.delete("all")
        self.minis, self.caixas = [], []
        x = 0
        for i, pg in enumerate(self.paginas):
            im = self.imagem(pg).copy()
            im.thumbnail((p(110), p(96)), Image.LANCZOS)
            foto = ImageTk.PhotoImage(im)
            self.minis.append(foto)
            larg = max(im.width + p(16), p(76))
            sel = i == self.atual
            c.create_rectangle(x + 2, 2, x + larg, p(124), fill=CARTAO if sel else PAINEL,
                               outline=AZUL if sel else BORDA, width=p(2) if sel else 1)
            c.create_image(x + larg // 2 + 1, p(54), image=foto)
            c.create_text(x + larg // 2 + 1, p(113), text=str(i + 1), fill=TEXTO if sel else FRACO, font=self.f(11, sel))
            self.caixas.append((x, x + larg))
            x += larg + p(8)
        c.configure(scrollregion=(0, 0, max(x, c.winfo_width()), p(128)), xscrollincrement=p(60))
        if self.paginas and x > c.winfo_width():
            c.xview_moveto(max(0, self.caixas[self.atual][0] - c.winfo_width() / 2) / x)
        else:
            c.xview_moveto(0)

    def animar(self):
        c = self.barra
        c.delete("all")
        if not self.ocupado:
            return
        w = max(c.winfo_width(), 1)
        self.fase = (self.fase + self.px(12)) % (w + self.px(220))
        c.create_rectangle(self.fase - self.px(220), 0, self.fase, self.px(4), fill=AZUL, outline="")
        self.t.after(25, self.animar)

    # ── ações ──
    def mudar_origem(self, v):
        self.alimentador = v
        self.guardar()
        self.atualizar()

    def mudar_dpi(self, v):
        self.dpi = v
        self.guardar()
        self.atualizar()

    def guardar(self):
        gravar_config({"alimentador": self.alimentador, "dpi": self.dpi, "pasta": self.pasta,
                       "impressora": self.impressora.get()})

    def escolher(self):
        d = filedialog.askdirectory(initialdir=self.pasta)
        if d:
            self.pasta = os.path.normpath(d)
            self.guardar()
            self.atualizar()

    def abrir_pasta(self):
        try:
            Path(self.pasta).mkdir(parents=True, exist_ok=True)
            os.startfile(self.pasta)
        except OSError as e:
            messagebox.showerror("Pasta", str(e))

    def abrir_pdf(self):
        try:
            os.startfile(self.ultimo)
        except OSError as e:
            messagebox.showerror("PDF", str(e))

    def marcar(self, texto, cor):
        self.ponto.delete("all")
        self.ponto.create_oval(1, 1, self.px(9), self.px(9), fill=cor, outline="")
        self.conexao.config(text=texto)

    def verificar(self):
        url_txt = self.impressora.get()

        def trabalho():
            try:
                e = estado_impressora(url_da(url_txt))
                r = ("Impressora pronta", VERDE2) if e == "Idle" else ("Impressora ocupada", "#F5A524")
            except Exception:
                r = ("Impressora não encontrada", VERMELHO)
            try:
                self.t.after(0, self.marcar, *r)
            except (RuntimeError, tk.TclError):
                pass

        threading.Thread(target=trabalho, daemon=True).start()

    def nova_pagina(self, jpg, dpi):
        self.paginas.append({"jpg": jpg, "giro": 0, "dpi": dpi})
        self.atual = len(self.paginas) - 1
        self.atualizar(f"Digitalizando... {len(self.paginas)} página(s)")

    def iniciar(self):
        if self.ocupado:
            return
        self.guardar()
        alim, q, url_txt = self.alimentador, self.dpi, self.impressora.get()
        self.ocupado, self.ultimo = True, None
        self.marcar("Digitalizando...", AZUL2)
        self.atualizar("Digitalizando... não mexa nas folhas.")
        self.animar()

        def trabalho():
            try:
                imagens, avisos = coletar(url_da(url_txt), alim, q, lambda j: self.t.after(0, self.nova_pagina, j, q))
                self.t.after(0, self.terminou, len(imagens), avisos)
            except ConnectionError:
                self.t.after(0, self.falhou, "A impressora não respondeu. Confira se ela está ligada e se este "
                                             "computador está na mesma rede Wi-Fi dela.")
            except Exception as e:  # mostra qualquer falha na tela, em vez de travar o botão
                self.t.after(0, self.falhou, f"Falha na digitalização: {e}")

        threading.Thread(target=trabalho, daemon=True).start()

    def terminou(self, n, avisos):
        self.ocupado = False
        if not n:
            return self.falhou("Alimentador vazio: coloque as folhas com a face para cima e tente de novo.")
        if not self.nome.get().strip():
            self.nome.set(f"Digitalizacao_{datetime.now():%Y-%m-%d_%H%M}")
        self.atualizar(f"{n} página(s) digitalizada(s). Confira, dê um nome e clique em Salvar PDF.")
        self.verificar()
        if avisos:
            messagebox.showwarning("Atenção", "\n".join(avisos) + "\n\nConfira o número de páginas.")

    def falhou(self, texto):
        self.ocupado = False
        self.atualizar(texto)
        self.estado.config(fg=VERMELHO)
        self.verificar()
        messagebox.showerror("Digitalização", texto)

    def ir(self, passo):
        novo = self.atual + passo
        if 0 <= novo < len(self.paginas):
            self.atual = novo
            self.atualizar()

    def _tecla(self, e, passo):
        if not isinstance(e.widget, tk.Entry):
            self.ir(passo)

    def clicar_tira(self, e):
        x = self.tira.canvasx(e.x)
        for i, (a, b) in enumerate(self.caixas):
            if a <= x <= b:
                self.atual = i
                self.atualizar()

    def girar(self, graus):
        pg = self.paginas[self.atual]
        pg["giro"] = (pg["giro"] + graus) % 360
        self.atualizar()

    def remover(self):
        if messagebox.askyesno("Remover", f"Remover a página {self.atual + 1}?"):
            self.paginas.pop(self.atual)
            self.atual = max(0, min(self.atual, len(self.paginas) - 1))
            self.atualizar("Página removida.")

    def descartar(self):
        if messagebox.askyesno("Descartar", f"Descartar as {len(self.paginas)} página(s) sem salvar?"):
            self.paginas.clear()
            self.atual = 0
            self.nome.set("")
            self.atualizar("Páginas descartadas.")

    def salvar(self):
        if self.ocupado or not self.paginas:
            return
        try:
            Path(self.pasta).mkdir(parents=True, exist_ok=True)
            arq = caminho_livre(self.pasta, self.nome.get())
            fazer_pdf([p["jpg"] for p in self.paginas], arq, [p["dpi"] for p in self.paginas],
                      [p["giro"] for p in self.paginas])
        except (OSError, ValueError) as e:
            return messagebox.showerror("Salvar", f"Não consegui salvar o PDF: {e}")
        n = len(self.paginas)
        self.ultimo = arq
        self.paginas.clear()
        self.atual = 0
        self.nome.set("")
        self.atualizar(f"Salvo: {arq.name} ({n} página(s))")
        self.estado.config(fg=VERDE2)

    def fechar(self):
        if self.ocupado and not messagebox.askyesno("Sair", "Há uma digitalização em andamento. Sair mesmo assim?"):
            return
        if self.paginas and not messagebox.askyesno("Sair", "Há páginas sem salvar. Sair e perder?"):
            return
        self.t.destroy()


def icone_janela():
    im = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((8, 8, 248, 248), 56, fill=AZUL)
    d.rounded_rectangle((76, 52, 180, 204), 12, fill="white")
    for y in (86, 108, 150, 172):
        d.line((96, y, 160, y), fill="#B7C6E8", width=9)
    d.rounded_rectangle((48, 123, 208, 137), 7, fill="#7CF0B0")
    return im


def abrir_janela():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("obra.digitalizar")
    except (AttributeError, OSError):
        pass
    t = tk.Tk()
    foto = ImageTk.PhotoImage(icone_janela())
    t.iconphoto(True, foto)
    t._icone = foto
    app = App(t)
    t.update_idletasks()
    try:  # barra de título escura
        h = ctypes.windll.user32.GetParent(t.winfo_id())
        v = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(h, 20, ctypes.byref(v), ctypes.sizeof(v))
    except (AttributeError, OSError):
        pass
    return t, app


def exemplo(n):
    im = Image.new("L", (827, 1169), 250)
    d = ImageDraw.Draw(im)
    d.rectangle((80, 90, 330, 150), fill=60)
    d.rectangle((220, 230, 610, 250), fill=40)
    for i in range(22):
        d.rectangle((90, 320 + i * 30, 737 - (i * 53) % 190, 328 + i * 30), fill=110)
    d.line((90, 1040, 420, 1040), fill=40, width=3)
    d.text((90, 1060), f"EXEMPLO {n}", fill=40)
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


def teste(real=None, foto=None):
    if real:
        imagens, _ = coletar(url_da(""), False, 100)
        fazer_pdf(imagens, real, 100)
        return f"AUDITORIA OK: {len(imagens)} página da impressora, {Path(real).stat().st_size} bytes"
    if foto:
        from PIL import ImageGrab
        global CONFIG
        CONFIG = Path(tempfile.gettempdir()) / "digitalizar_teste.json"
        t, app = abrir_janela()
        for i in range(4):
            app.paginas.append({"jpg": exemplo(i + 1), "giro": 0, "dpi": 100})
        app.atual = 1
        app.nome.set("Declaração - exemplo")
        app.atualizar("4 página(s) digitalizada(s). Confira, dê um nome e clique em Salvar PDF.")
        app.marcar("Impressora pronta", VERDE2)

        def tirar():
            x, y = t.winfo_rootx(), t.winfo_rooty()
            ImageGrab.grab((x, y, x + t.winfo_width(), y + t.winfo_height()), all_screens=True).save(foto)
            t.destroy()

        t.attributes("-topmost", True)
        t.after(1200, tirar)
        t.mainloop()
        return "AUDITORIA OK"

    jpg = (b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x0b\x08\x00\x64\x00\x50\x01\x01\x11\x00\xff\xd9")
    assert medidas(jpg) == (80, 100, 1)

    class R:
        def __init__(self, c, s=200):
            self.content, self.status_code = c, s

    class Falsa:
        folhas = 3

        def post(self, url, data, **k):
            if b"/CreateScanJob<" in data:
                return R(b"<s:JobId>1</s:JobId><s:JobToken>t</s:JobToken>")
            if self.folhas:
                self.folhas -= 1
                return R(jpg)
            return R(b"<SOAP-ENV:Value>SOAP-ENV:Sender</SOAP-ENV:Value><SOAP-ENV:Value>"
                     b"wscn:ClientErrorNoImagesAvailable</SOAP-ENV:Value>", 400)

    vistas = []
    imagens, avisos = coletar("x", True, 200, vistas.append, sessao=Falsa())
    assert len(imagens) == 3 and vistas == imagens and not avisos
    with tempfile.TemporaryDirectory() as d:
        arq = caminho_livre(d, 'a/b:"c".pdf')
        assert arq.name == "a-b--c-.pdf"
        fazer_pdf(imagens, arq, [200, 100, 200], [0, 90, 270])
        b = arq.read_bytes()
        assert b.startswith(b"%PDF") and b"/Count 3" in b and b.count(b"/DCTDecode") == 3 and b"/Rotate 270" in b
        ini = int(b.rsplit(b"startxref\n", 1)[1].split()[0])
        assert b[ini:ini + 4] == b"xref"
        assert caminho_livre(d, "a-b--c-").name == "a-b--c- (2).pdf"
        # tela: salvar, girar e fechar sem tocar na configuração real
        CONFIG = Path(d) / "config.json"
        t, app = abrir_janela()
        t.withdraw()
        app.pasta = d
        app.paginas = [{"jpg": exemplo(1), "giro": 0, "dpi": 100}, {"jpg": exemplo(2), "giro": 0, "dpi": 100}]
        app.atualizar()
        app.girar(90)
        app.ir(1)
        app.mudar_dpi(300)
        app.nome.set("tela")
        app.salvar()
        assert (Path(d) / "tela.pdf").exists() and not app.paginas and app.dpi == 300
        t.destroy()
    return "AUDITORIA OK"


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] in (["--teste"], ["--real"], ["--foto"]):
        try:
            texto = teste(a[1] if a[0] == "--real" else None, a[1] if a[0] == "--foto" else None)
        except Exception as e:
            import traceback
            texto = f"FALHOU: {type(e).__name__} {e}\n{traceback.format_exc()}"
        Path(a[-1]).write_text(texto, encoding="utf-8")
        sys.exit(0 if texto.startswith("AUDITORIA OK") else 1)
    t, app = abrir_janela()
    app.verificar()
    t.mainloop()
