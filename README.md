# Digitalizar

Programa simples, de um arquivo só, para digitalizar pela rede com uma impressora
Brother (protocolo WS-Scan / eSCL) e salvar o resultado em PDF. Sem instalar driver,
sem TWAIN, sem nuvem — só Python e `requests`.

- Alimentador ou vidro.
- Mostra as páginas antes de salvar: dá para girar ou remover qualquer uma.
- Salva um PDF com as imagens, sem recomprimir.
- Não envia nada para lugar nenhum: só digitaliza e grava localmente.

## Usar sem instalar nada

Baixe o `.exe` da [última versão](../../releases/latest) e dê dois cliques.
Windows 10/11, 64 bits. Não precisa de driver nem de instalação.

> O Windows pode mostrar **"O Windows protegeu o computador"** na primeira vez,
> porque o programa ainda não tem reputação (SmartScreen). Isso é esperado para
> qualquer `.exe` novo e independente, mesmo sem nenhum problema real: clique em
> **Mais informações > Executar assim mesmo**. O código está todo neste
> repositório para quem quiser conferir antes.

## Instalar por gerenciador de pacotes

```powershell
# Scoop
scoop bucket add digitalizar https://github.com/passosmuriloeng-byte/scoop-digitalizar
scoop install digitalizar

# Winget (depois de aceito no repositório oficial)
winget install MuriloPassos.Digitalizar
```

## Rodar a partir do código

```bash
pip install -r requirements.txt
python src/digitalizar.py
```

Se a impressora não for encontrada automaticamente, digite o IP dela na tela
(em **Impressora**).

## Gerar o `.exe`

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name Digitalizar src/digitalizar.py
```

O workflow em `.github/workflows/build.yml` faz isso sozinho a cada *tag* nova
(`vX.Y.Z`) e anexa o `.exe` à Release.

## Licença

MIT — veja [LICENSE](LICENSE).
