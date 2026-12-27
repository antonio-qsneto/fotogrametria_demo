# Fotogrametria de vídeo em CPU

Desenvolvedor: **Antonio Neto** · <prof.antonioqsneto@gmail.com>

O programa reconstrói uma nuvem de pontos 3D colorida em PLY a partir de um MP4 gravado ao redor de um objeto. O OpenCV seleciona os quadros, o COLMAP calcula as poses das câmeras e o modelo esparso, e o OpenMVS estima e funde os mapas de profundidade.

## Interface web

Na raiz do projeto, onde está o `docker-compose.yml`, confirme que a pasta `output/` existe. Use Docker com Compose v2 no Linux ou Docker Desktop em modo de contêineres Linux no Windows.

```sh
docker compose up --build -d web
```

Abra [localhost:8080](http://localhost:8080). A interface é publicada somente em loopback. FastAPI, Three.js e a fonte IBM Plex Mono são instalados durante o build e servidos pelo próprio contêiner. A página e o pipeline não dependem de CDN, conta externa ou processamento remoto.

Arraste um MP4 de até 2 GiB, confira a prévia e escolha o perfil ou configure os parâmetros manualmente. **Iniciar reconstrução** envia o vídeo e começa o pipeline. Em **Atividade**, acompanhe a etapa, o tempo acumulado e os logs. **Cancelar** interrompe a execução. **Retomar processamento** reaproveita as etapas já validadas. O serviço executa um trabalho por vez com 2 CPUs e 5 GiB de RAM. Se o serviço for reiniciado, um trabalho interrompido fica disponível no seletor de trabalhos.

O visualizador abre a nuvem mais recente disponível e atualiza a vista quando um trabalho termina. Arraste para girar, use a roda para aproximar e arraste com o botão direito para deslocar. Use o controle de centralização para restaurar a vista.

O visualizador exige WebGL 2 e recebe até 200 mil pontos por nuvem para limitar o consumo da GPU integrada. A porcentagem no controle de pontos é relativa a essa amostra. A densidade usa contagem em células 3D da amostra e a profundidade acompanha a câmera. Os downloads usam todos os pontos. O **PLY binário** mantém os canais RGB e o **XYZ RGB** exporta as colunas `x y z r g b` em texto. O formato escolhido no formulário define o download inicial. O PLY continua sendo o resultado original do pipeline.

Os uploads, checkpoints, metadados, logs e resultados novos ficam em `output/web/jobs/`. Os PLY anteriores continuam nas respectivas pastas de saída. O comando original de linha de comando segue disponível. Em máquinas com 8 GB, evite rodar uma reconstrução pela linha de comando enquanto a interface estiver processando outro vídeo.

Para parar a interface e manter os arquivos, use `docker compose stop web`. Se a sua conta não usa UID e GID 1000, exporte `DOCKER_UID` e `DOCKER_GID` antes de iniciar o serviço, conforme o exemplo da seção seguinte.

O teste completo em Chromium dentro do Docker usou o vídeo fornecido. Foram verificados o envio por drag-and-drop, a prévia, o cancelamento durante a extração de SIFT, a retomada com reutilização dos quadros, o progresso por SSE e a abertura automática do PLY ao concluir. Também foram testados os downloads PLY e XYZ RGB, a projeção ortográfica, a tela cheia e o layout móvel. A página fez todas as requisições ao serviço local durante o teste.

## Windows com Radeon RX 580

Use Windows x64 com virtualização habilitada, Docker Desktop aberto no backend WSL 2 e contêineres Linux selecionados. Recomendamos pelo menos 8 GB de RAM na máquina, 2 CPUs e 5 GiB disponíveis ao Docker e 15 GiB livres para o projeto e os dados. O build também precisa de espaço no disco do Docker Desktop. [Requisitos do Docker Desktop para Windows](https://docs.docker.com/desktop/setup/install/windows-install/) · [Configuração do WSL 2 no Docker Desktop](https://docs.docker.com/desktop/features/wsl/)

Na pasta do projeto, execute o mesmo comando usado no Linux:

```sh
docker compose up --build -d web
```

Abra [localhost:8080](http://localhost:8080). Para verificar o ambiente e os binários depois do build, rode o diagnóstico dentro de um contêiner temporário:

```sh
docker compose run --rm --no-deps --entrypoint python web /app/server.py --check-system
```

O diagnóstico identifica Linux sob WSL 2 pelo kernel e mede a CPU, a memória e o espaço disponível em `output/`. A GPU e o sistema do navegador são verificados na tela **Sistema**. Python e as ferramentas de fotogrametria são instalados exclusivamente na imagem Docker.

A Radeon RX 580 pode acelerar a visualização Three.js via WebGL 2 no navegador Windows, com o driver AMD e a aceleração gráfica do navegador habilitados. Em **Sistema**, a interface mostra o sistema do navegador, o renderizador que ele disponibiliza e os recursos detectados no contêiner. Se aparecer um renderizador por software, confira o driver e as configurações gráficas do navegador. [Driver AMD para a Radeon RX 580](https://www.amd.com/en/support/downloads/drivers.html/graphics/radeon-600-500-400/radeon-rx-500-series/radeon-rx-580.html) · [WebGL e aceleração gráfica](https://developer.mozilla.org/en-US/docs/Web/API/WebGL_API)

O processamento de SIFT e a densificação continuam em CPU. O caminho GPU do OpenMVS usa CUDA, e o suporte oficial de GPU do Docker Desktop para Windows atende placas NVIDIA. [GPU no Docker Desktop para Windows](https://docs.docker.com/desktop/features/gpu/) · [OpenMVS 2.3.0](https://github.com/cdcseacave/openMVS/tree/v2.3.0)

Para usar a linha de comando no Windows, coloque um MP4 real em `input/` e rode `docker compose run --rm fotogrametria /input/seu-video.mp4`. O vídeo de exemplo pode ser acessado diretamente como `/video/video_01.mp4`, sem depender do link simbólico da instalação Linux. Os arquivos em `output/` ficam acessíveis pelo Explorador de Arquivos.

## Construir e rodar

Execute na raiz do projeto com acesso ao daemon Docker. Confirme que as pastas `input/`, `video/` e `output/` existem, mesmo se estiverem vazias. A construção usa a internet para baixar a imagem Debian Bookworm, os pacotes e o código-fonte. A execução pela CLI roda localmente em um contêiner com a rede desativada.

```sh
docker compose build fotogrametria
docker compose run --rm fotogrametria /input/seu-video.mp4
```

Coloque o arquivo `seu-video.mp4` em `input/` ou ajuste o comando para o nome real do arquivo. Se a sua cópia incluir `video/video_01.mp4`, você pode usar `docker compose run --rm fotogrametria /video/video_01.mp4`. Os diretórios `input/` e `video/` são montados em somente leitura.

O usuário do contêiner tem UID e GID 1000 por padrão. Se os seus forem diferentes, use os valores da conta local para manter a propriedade dos arquivos em `output/`.

```sh
DOCKER_UID="$(id -u)" DOCKER_GID="$(id -g)" \
  docker compose run --rm fotogrametria /input/seu-video.mp4
```

O Compose limita a execução a 2 CPUs e 5 GB de RAM, com swap adicional desabilitada. A compilação do OpenMVS tem limite de dois trabalhos simultâneos. A imagem usa COLMAP 3.8 e OpenMVS 2.3.0, compilado sem CUDA e OpenGL. O SIFT e o matcher do COLMAP usam CPU. [COLMAP no Debian Bookworm](https://packages.debian.org/bookworm/colmap) · [OpenMVS 2.3.0](https://github.com/cdcseacave/openMVS/tree/v2.3.0) · [Limites do Docker Compose](https://docs.docker.com/reference/compose-file/services/)

## Como funciona o pipeline

A interface envia o MP4 e os parâmetros ao FastAPI. O servidor chama o mesmo [`main.py`](main.py) usado na linha de comando e encaminha o progresso ao navegador por SSE (*Server-Sent Events*).

| Etapa | Ferramenta | O que acontece |
| --- | --- | --- |
| 1. Selecionar quadros | OpenCV | Amostra o vídeo a 2 quadros por segundo por padrão, reduz o lado maior para até 1280 pixels mantendo a proporção e descarta quadros borrados ou muito parecidos com o último aceito. |
| 2. Extrair características | COLMAP · `feature_extractor` | O SIFT identifica detalhes locais, como cantos e texturas, e grava seus descritores em um banco SQLite. |
| 3. Encontrar correspondências | COLMAP · `exhaustive_matcher` ou `sequential_matcher` | Compara os descritores entre quadros e verifica a consistência geométrica dos pares. No modo automático, usa o matcher exaustivo com até 60 quadros aceitos e o sequencial acima desse limite. |
| 4. Reconstruir a geometria esparsa | COLMAP · `mapper` | Estima a posição e a orientação das câmeras e triangula os detalhes observados de ângulos diferentes. O pipeline escolhe o modelo com mais câmeras registradas. |
| 5. Corrigir a distorção | COLMAP · `image_undistorter` | Corrige a distorção das imagens e prepara o modelo calibrado para a etapa densa. |
| 6. Converter o modelo | OpenMVS · `InterfaceCOLMAP` | Converte o modelo esparso e as referências às imagens corrigidas para uma cena no formato MVS. |
| 7. Gerar a nuvem densa | OpenMVS · `DensifyPointCloud` | Estima mapas de profundidade a partir de vistas sobrepostas, funde estimativas consistentes e atribui cores RGB aos pontos. |

O resultado é um **PLY binário com coordenadas XYZ e cores RGB**. A interface também oferece o download em **XYZ RGB** em texto. A geração dos pontos acontece na CPU. O Three.js usa WebGL 2 apenas para visualizar o PLY no navegador.

A etapa densa usa as câmeras registradas no modelo esparso selecionado. Se parte do vídeo ficar fora desse modelo, a reconstrução pode ter cobertura parcial mesmo quando a gravação mostra uma volta de 360°.

## Resultados e retomada

- `output/<vídeo>-<identificador>.ply` contém as coordenadas XYZ e as cores RGB. O programa verifica o cabeçalho, a contagem, o tamanho do corpo binário e as coordenadas antes de publicar o arquivo.
- `output/work/<vídeo>-<identificador>/` contém os quadros, os bancos SQLite, os modelos e os logs. `pipeline.log` registra contagens e tempos de execução. Os logs por ferramenta incluem os comandos e sua saída.
- Para retomar após uma interrupção, repita o comando com os mesmos argumentos. O programa reutiliza as etapas concluídas cujos arquivos passam na validação. Uma etapa incompleta e suas dependentes são recalculadas. Se a densificação for interrompida, os mapas parciais são descartados na retomada.
- Alterar o conteúdo do vídeo, os parâmetros de reconstrução ou o código do pipeline cria outro identificador e preserva os trabalhos anteriores.

## Parâmetros

```sh
docker compose run --rm fotogrametria --help
docker compose run --rm fotogrametria --check-tools
```

| Argumento | Padrão | Efeito |
| --- | --- | --- |
| `--fps` | `2` | Taxa alvo. A amostragem utiliza a taxa nominal do MP4. |
| `--max-frames` | `160` | Limita o número de candidatos antes dos filtros. Em vídeos longos com contagem de quadros conhecida, reduz a frequência para distribuir os candidatos ao longo do clipe. |
| `--max-size` | `1280` | Limita o lado maior do quadro em pixels e mantém a proporção. |
| `--blur-threshold` | `20` | Variância mínima do Laplaciano do quadro redimensionado. Use `0` para desabilitar. |
| `--duplicate-threshold` | `1` | Diferença média em tons de cinza entre miniaturas do candidato e do último quadro aceito. Use `0` para desabilitar. |
| `--threads` | `2` | Usa uma ou duas threads nas ferramentas com essa opção. |
| `--camera-model` | `SIMPLE_RADIAL` | Modelo da câmera, com intrínsecos compartilhados entre os quadros. |
| `--features` | `4096` | Limite de descritores SIFT por imagem. |
| `--matcher` | `auto` | Usa o matcher exaustivo com até 60 quadros aceitos e o sequencial acima disso. Aceita `exhaustive` ou `sequential`. |
| `--overlap` | `10` | Tamanho da janela no matcher sequencial. |
| `--min-registered` | `5` | Número mínimo de câmeras registradas para aceitar um modelo esparso. |
| `--dense-level` | `1` | Quantidade de reduções por fator dois na densificação. |
| `--dense-size` | `640` | Limite da resolução usada na densificação. |
| `--dense-views` | `4` | Máximo de vistas vizinhas por mapa de profundidade. |
| `--fuse-views` | `2` | Mínimo de vistas que precisam concordar para fundir um ponto. |
| `--geometric-iters` | `1` | Iterações de consistência geométrica. |
| `--work-dir` | `/output/work` | Diretório dos intermediários. |
| `--output-dir` | `/output` | Diretório do PLY final. Use um caminho montado para persistir os resultados. |

Se o processo for encerrado pelo limite de memória, reduza a quantidade de quadros e a resolução da etapa densa. A redução de quadros pode dificultar a correspondência se a câmera se mover muito entre as posições.

```sh
docker compose run --rm fotogrametria /input/video.mp4 \
  --max-frames 100 --dense-size 480 --dense-views 3 --threads 1
```

## Limitações

- O vídeo deve mostrar uma órbita física da câmera em torno de um objeto parado, com paralaxe e sobreposição. Uma panorâmica esférica equiretangular, a rotação da câmera a partir de um ponto fixo ou a rotação do objeto com fundo estático podem exigir preparação específica.
- Superfícies lisas, reflexivas ou transparentes, foco variável e compressão forte podem impedir o registro de câmeras ou deixar lacunas. Se o modelo se fragmentar, o programa seleciona o componente com mais câmeras registradas. A cobertura final depende desse componente.
- O PLY tem escala arbitrária e pode incluir o fundo visível. A saída é uma nuvem de pontos, sem malha ou escala métrica calibrada.
- O matcher exaustivo testa todos os pares e seu custo cresce quadraticamente. A janela sequencial reduz esse custo, mas pode não associar as extremidades da órbita. Em um Celeron de dois núcleos, o tempo depende da quantidade, resolução e qualidade dos quadros.
- Se o vídeo for de curta duração e o pipeline rejeitar a quantidade de quadros, aumente `--fps` ou ajuste os limiares após consultar as contagens no log.

## Verificação

O Dockerfile executa `--check-tools` durante a construção para conferir os binários e as opções das CLIs. A execução normal repete essa checagem e valida os resultados ao final de cada etapa. Para verificar a retomada e a reconstrução com o vídeo fornecido, execute duas vezes o comando de processamento. A primeira execução bem-sucedida produz o PLY, e a segunda informa que os checkpoints foram recuperados.

O `docker compose build` foi concluído e o vídeo fornecido foi processado no Manjaro com os parâmetros padrão. A execução levou cerca de dois minutos, aceitou 24 quadros de 720 × 1280 e registrou 8 câmeras no maior componente. O arquivo `output/video-d51f944679c8f91f.ply` foi validado com 44.740 pontos coloridos. A cobertura é parcial, conforme o número de câmeras registradas. Ao repetir a execução, os sete checkpoints foram recuperados.

No mesmo vídeo, `docker compose run --rm fotogrametria /input/video.mp4 --fps 4` registrou 18 dos 48 quadros no maior componente e produziu `output/video-fb068c41e14313c1.ply` com 74.585 pontos coloridos em 4 min 19 s. Essa execução ampliou a cobertura, que permaneceu parcial. Um caminho de entrada inexistente foi testado e retornou código 1 com uma mensagem de erro.
