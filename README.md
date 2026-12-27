# Fotogrametria de vídeo em CPU

**Antonio Neto** · <prof.antonioqsneto@gmail.com>

## Execução

- Requisitos: Docker com Compose v2 e contêineres Linux.
- Execute na raiz do projeto. Crie `output/` para a interface web e `input/`, `video/` e `output/` para a CLI, caso não existam.
- Limites por contêiner: 2 CPUs e 5 GiB de RAM.

### Interface web

```sh
docker compose up --build -d web
```

1. Abra [localhost:8080](http://localhost:8080).
2. Envie um MP4 de até 2 GiB, escolha o perfil e clique em **Iniciar reconstrução**.
3. Acompanhe os logs em **Atividade**. Use **Cancelar** ou **Retomar processamento**.
4. Visualize a nuvem em WebGL 2 e baixe o arquivo **PLY** ou **XYZ RGB**.

```sh
docker compose run --rm --no-deps --entrypoint python web /app/server.py --check-system
docker compose stop web
```

### Linha de comando

Coloque `seu-video.mp4` em `input/`:

```sh
docker compose build fotogrametria
docker compose run --rm fotogrametria /input/seu-video.mp4
```

- Vídeo de exemplo, se disponível: `/video/video_01.mp4`.
- Para retomar, repita o comando com os mesmos argumentos.
- No Linux, ajuste `DOCKER_UID` e `DOCKER_GID` se a conta local usar valores diferentes de 1000.

## Pipeline

| Etapa | Ferramenta | Saída |
| --- | --- | --- |
| 1. Selecionar quadros | OpenCV | Imagens redimensionadas e filtradas por nitidez e similaridade. |
| 2. Extrair características | COLMAP · `feature_extractor` | Descritores SIFT no banco SQLite. |
| 3. Encontrar correspondências | COLMAP · `exhaustive_matcher` ou `sequential_matcher` | Pares de imagens com correspondências verificadas. |
| 4. Reconstruir a geometria esparsa | COLMAP · `mapper` | Poses das câmeras e pontos 3D triangulados. |
| 5. Corrigir a distorção | COLMAP · `image_undistorter` | Imagens corrigidas e modelo calibrado. |
| 6. Converter o modelo | OpenMVS · `InterfaceCOLMAP` | Cena MVS com câmeras, imagens e pontos esparsos. |
| 7. Gerar a nuvem densa | OpenMVS · `DensifyPointCloud` | Mapas de profundidade fundidos em uma nuvem PLY de pontos XYZ com cores RGB. |

- Web: FastAPI executa [`main.py`](main.py) e envia o progresso por SSE. Three.js exibe a nuvem no navegador.
- Processamento: CPU. A densificação usa o componente com mais câmeras registradas, o que pode resultar em cobertura parcial.

## Arquivos gerados

| Caminho | Conteúdo |
| --- | --- |
| `output/*.ply` | Nuvens coloridas geradas pela CLI. |
| `output/work/` | Quadros, bancos SQLite, modelos intermediários, logs e checkpoints da CLI. |
| `output/web/jobs/` | Vídeos enviados, logs, checkpoints e resultados da interface web. |

## Parâmetros da CLI

```sh
docker compose run --rm fotogrametria --help
docker compose run --rm fotogrametria --check-tools
```

| Argumento | Padrão | Efeito |
| --- | --- | --- |
| `--fps` | `2` | Taxa alvo de amostragem em quadros por segundo. |
| `--max-frames` | `160` | Máximo de quadros candidatos, antes dos filtros. |
| `--max-size` | `1280` | Limite do lado maior da imagem em pixels. |
| `--blur-threshold` | `20` | Variância mínima do Laplaciano. Use `0` para desativar o filtro. |
| `--duplicate-threshold` | `1` | Diferença média máxima para considerar dois quadros similares. Use `0` para desativar o filtro. |
| `--threads` | `2` | Uma ou duas threads nas ferramentas que oferecem essa opção. |
| `--camera-model` | `SIMPLE_RADIAL` | Modelo de câmera com intrínsecos compartilhados. |
| `--features` | `4096` | Limite de descritores SIFT por imagem. |
| `--matcher` | `auto` | Exaustivo até 60 quadros aceitos, sequencial acima disso. Aceita `exhaustive` ou `sequential`. |
| `--overlap` | `10` | Tamanho da janela no matcher sequencial. |
| `--min-registered` | `5` | Mínimo de câmeras registradas no modelo esparso. |
| `--dense-level` | `1` | Número de reduções de resolução por fator dois. |
| `--dense-size` | `640` | Limite de resolução da etapa densa. |
| `--dense-views` | `4` | Máximo de vistas vizinhas por mapa de profundidade. |
| `--fuse-views` | `2` | Mínimo de vistas consistentes por ponto fundido. |
| `--geometric-iters` | `1` | Iterações de consistência geométrica. |
| `--work-dir` | `/output/work` | Diretório de arquivos intermediários. |
| `--output-dir` | `/output` | Diretório do PLY final. |

### Exemplo com menor consumo de memória

```sh
docker compose run --rm fotogrametria /input/seu-video.mp4 --max-frames 100 --dense-size 480 --dense-views 3 --threads 1
```

## Limitações

- Grave com paralaxe e sobreposição entre os quadros. Superfícies lisas, reflexivas ou transparentes podem deixar lacunas.
- O PLY contém pontos coloridos em escala arbitrária. O visualizador mostra até 200 mil pontos por nuvem e o download inclui todos os pontos.
