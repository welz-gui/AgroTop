"""API FastAPI de Produção do AgroTop (Spec 0044 + Spec 0048 + Spec 0050 + Spec 0052).

Expõe autenticação JWT com refresh tokens revogáveis e endpoints essenciais de dados,
reaproveitando a camada de serviços e repositórios existente.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
import hashlib
from urllib.parse import quote
import json
import logging
import os
import re
import sqlite3
from typing import Annotated, Any, Optional

import psycopg2.errors
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address

from backend_api.auth import (
    authenticate_user,
    claims_do_cabecalho,
    create_access_token,
    create_refresh_token,
    exigir_admin,
    get_current_user,
    revoke_refresh_token,
    verify_refresh_token,
)
from backend_api.config import ACCESS_TOKEN_EXPIRE_SECONDS
from backend_api.idempotency import executar_idempotente
from backend_api.schemas import (
    AtestadoUploadInput,
    EvidenciaOutput,
    EvidenciaResumoOutput,
    AnimalDetail,
    AnimalSummary,
    AlertasOutput,
    CancelarAplicacaoInput,
    CancelarRegistroInput,
    CarenciaOutput,
    ConfirmarRegistroSdaInput,
    ConfirmarTratoInput,
    CorrigirAplicacaoInput,
    CorrigirMovimentacaoInput,
    CorrigirPesagemInput,
    CriarLoteInput,
    DashboardResumoOutput,
    DispositivoOutput,
    ExcecaoSdaInput,
    ImportarPesagensOutput,
    InsumoInventarioOutput,
    LoginInput,
    LogoutInput,
    LoteSummary,
    MedicamentoInput,
    MedicamentosOutput,
    MovimentarInput,
    MovimentacaoRegistroOutput,
    MovimentarOutput,
    MudarStatusDispositivoInput,
    MudarStatusDispositivoOutput,
    OkOutput,
    PesagemInput,
    PesagemOutput,
    PesagemRegistroOutput,
    PerimetroOutput,
    PhotoSummary,
    PhotoUploadInput,
    PhotoUploadOutput,
    PrevisaoEstoqueOutput,
    ProtocoloOutput,
    RecomendacaoItem,
    RefreshInput,
    RefreshOutput,
    RelatorioInventarioItemOutput,
    RelatorioPesagemItemOutput,
    RevisaoAplicacaoOutput,
    RevisaoMovimentacaoOutput,
    RevisaoPesagemOutput,
    SalvarPerimetroInput,
    StatusOficialOutput,
    TokenOutput,
    TratoPendenteOutput,
    UserSummary,
    VacinacaoBruceloseDetalheOutput,
    VacinacaoBruceloseInput,
    VacinacaoBruceloseOutput,
    VacinacaoRegistradaOutput,
)
from database import (
    AGE_SOURCES,
    FeedingCheckData,
    LoteData,
    TratoJaConfirmado,
    add_feeding_check,
    add_lote,
    add_photo,
    check_low_stock,
    contexto_recomendacoes,
    get_alert_animals,
    get_all_lotes,
    get_gmd_target,
    get_lote,
    get_low_performance,
    get_pending_feedings,
    get_photo_image,
    get_photos,
    get_rebanho_stats,
    inventario_estoque,
    previsao_estoque,
    set_lote_poligono,
)
from repositories import contexto, escopo
from repositories.animais import (
    cancelar_movimentacao, corrigir_movimentacao, get_all_animals, get_all_animal_ids, get_animal,
    get_movements, move_animals_bulk, movimentacao_revisavel, MovementParams, OrigemDivergente,
)
from repositories.conexao import ping as ping_banco
from repositories.dispositivos import mudar_status, por_codigo
from repositories.pesagens import (
    WeighingCreate,
    add_weighing,
    importar_pesagens,
    pesagens_registradas,
    cancelar_pesagem,
    corrigir_pesagem,
    get_weighing_history,
    calculate_gmd,
    calculate_gmd_bulk,
    get_weighings,
    get_all_weighings,
    get_weighings_batch,
)
from repositories import vacinacao_brucelose
from services.seguranca import ip_do_cliente
from repositories.revisao import RegistroJaCancelado, RegistroNaoEncontrado, RevisaoNaoPermitida
from repositories.sanidade import (
    AplicacaoJaCancelada,
    AplicacaoNaoEncontrada,
    MedicationData,
    add_medication,
    cancelar_medicamento,
    corrigir_medicamento,
    dose_for_animal,
    get_medications,
    get_protocols,
    get_withdrawal_end,
    get_withdrawal_end_batch,
)
from repositories.evidencias import (
    LIMITE_BYTES as LIMITE_EVIDENCIA, EvidenciaGrandeDemais, EvidenciaInvalida, EvidenciaVazia,
    TipoNaoAceito,
)
from repositories.vacinacao_brucelose import (
    EstadoDaVacinacao, NovaVacinacao, VacinacaoInvalida, VacinacaoNaoEncontrada,
)
from services.estados_dispositivo import estados, transicao_permitida
from services.importacao import parse_pesagens
from services.geometria import perimetro_metros, validar
from services.qualidade import avaliar_pesagem
from services.tratamento import TratamentoInvalido
from services.recomendacoes import avaliar as avaliar_recomendacoes
from services.zootecnia import (
    calculate_gmd_total,
    get_age_category,
    get_age_display,
    kg_to_arrobas,
)

MAX_PHOTO_SIZE = 5 * 1024 * 1024  # 5 MB
ALLOWED_PHOTO_MIMES = {"image/jpeg", "image/png", "image/jpg"}
MAX_CSV_SIZE = 1 * 1024 * 1024  # 1 MB


def _ip_da_requisicao(request: Request) -> str:
    """Atrás do Cloud Run a conexão vem sempre do proxy: pelo endereço dela, o limite de login seria
    um só para todo mundo."""
    return ip_do_cliente(",".join(request.headers.getlist("X-Forwarded-For")), get_remote_address(request))


limiter = Limiter(key_func=_ip_da_requisicao)

# Aparelho que envia a escrita: o UUID aleatório que o app gera na instalação (`X-Device-Id`). Fora
# deste formato o valor é ignorado e a escrita segue, sem aparelho: ele vai para o banco e para a trilha.
_APARELHO_VALIDO = re.compile(r"[A-Za-z0-9._-]{8,64}")


async def _contexto_da_requisicao(request: Request):
    """Toda escrita que passa pela API é do app: grava origem `app` e o aparelho declarado
    (`repositories/contexto.py`, PNIB §6.2 e §14.1). É assíncrona de propósito: roda no mesmo contexto
    em que o endpoint (síncrono, numa thread) é despachado, então o valor chega a ele; ao fim da
    requisição o contexto volta ao que era.

    Também define aqui a propriedade que a pessoa pode ver (`repositories/escopo.py`)."""
    bruto = request.headers.get("X-Device-Id", "")
    tokens = contexto.definir("app", bruto if _APARELHO_VALIDO.fullmatch(bruto) else None)
    anterior = escopo.definir(claims_do_cabecalho(request.headers.get("Authorization")))
    try:
        yield
    finally:
        contexto.restaurar(tokens)
        escopo.restaurar(anterior)


app = FastAPI(
    title="AgroTop API de Produção",
    version="1.0.0",
    description="API RESTful para integração com aplicativos mobile e serviços externos.",
    dependencies=[Depends(_contexto_da_requisicao)],
    # Sem o esquema não há /docs nem /redoc: a lista das rotas não fica pública.
    # Em desenvolvimento, AGROTOP_API_DOCS=1 religa os três.
    openapi_url="/openapi.json" if os.environ.get("AGROTOP_API_DOCS") == "1" else None,
)
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def _tentativas_demais(_request: Request, _exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        content={"detail": "Muitas tentativas. Aguarde alguns minutos."})


app.add_middleware(SlowAPIMiddleware)


@app.exception_handler(sqlite3.IntegrityError)
@app.exception_handler(psycopg2.errors.ForeignKeyViolation)
async def _referencia_invalida(_request: Request, exc: Exception) -> JSONResponse:
    """Referência a algo que não existe (ex.: piquete ou protocolo apagado depois que o app o leu).
    Repetir não resolve: com 500 o app reenviaria para sempre; com 422 ele guarda para revisar."""
    if isinstance(exc, sqlite3.IntegrityError) and "FOREIGN KEY" not in str(exc):
        raise exc
    logging.getLogger("uvicorn.error").error("Registro recusado pelo banco", exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "Algo ligado a este registro (piquete, protocolo) não existe mais no "
                           "servidor. Atualize os dados e registre de novo."})


@app.exception_handler(escopo.ForaDoEscopo)
async def _fora_do_escopo(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def _entrada_invalida(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Igual ao padrão do FastAPI, sem devolver o valor recebido: infinito não cabe em JSON (virava
    500) e a entrada pode ser uma senha."""
    erros = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content={"detail": erros})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "AgroTop Backend API"}


@app.get("/health/db")
@limiter.limit("30/hour")
def health_db(request: Request) -> dict[str, str]:
    """Consulta real ao banco. Chamado a cada 2 dias por
    `.github/workflows/keepalive-db.yml` para o Supabase gratuito não pausar o
    projeto por inatividade; 503 com o banco pausado faz o workflow falhar."""
    try:
        ping_banco()
    except Exception:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Banco indisponível.")
    return {"status": "ok", "db": "ok"}


@app.get("/dashboard/resumo", response_model=DashboardResumoOutput)
def dashboard_resumo(
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> dict[str, Any]:
    stats = get_rebanho_stats()
    alertas = get_alert_animals()
    animals = get_all_animals()

    raca_counter: Counter[str] = Counter()
    for animal in animals:
        raca_bruta = animal.get("breed")
        raca = raca_bruta.strip() if isinstance(raca_bruta, str) and raca_bruta.strip() else "Não informada"
        raca_counter[raca] += 1

    distribuicao_por_raca = [
        {"raca": raca, "quantidade": count}
        for raca, count in raca_counter.most_common()
    ]

    return {
        "total_animais": stats.total,
        "peso_medio_kg": stats.avg_weight,
        "gmd_medio_kg_dia": stats.avg_gmd,
        "arrobas_produzidas": stats.arrobas_prod,
        "lotacao_ua_ha": stats.lotacao_ua_ha,
        "machos": stats.males,
        "femeas": stats.females,
        "alertas": {
            "sumidos": len(alertas["sumidos"]),
            "carencia": len(alertas["carencia"]),
            "prontos_para_abate": len(alertas["prontos"]),
        },
        "distribuicao_por_raca": distribuicao_por_raca,
    }


@app.get("/alertas", response_model=AlertasOutput)
def list_alertas(
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> dict[str, list[dict[str, Any]]]:
    """Expõe os alertas operacionais já calculados para o app web."""
    alertas = get_alert_animals()
    meta_gmd = get_gmd_target()

    return {
        "sumidos": [
            {
                "animal_id": str(animal["id"]),
                "breed": animal.get("breed") or "",
                "lote_id": str(animal["lote_id"]) if animal.get("lote_id") is not None else None,
                "peso_atual": float(animal["current_weight"]),
                "dias_sem_pesagem": int(animal["days_since_weighing"]),
            }
            for animal in alertas["sumidos"]
        ],
        "carencia": [
            {
                "animal_id": str(animal["id"]),
                "breed": animal.get("breed") or "",
                "carencia_ate": animal["withdrawal_end"],
                "dias_restantes": int(animal["days_remaining"]),
            }
            for animal in alertas["carencia"]
        ],
        "prontos_para_abate": [
            {
                "animal_id": str(animal["id"]),
                "breed": animal.get("breed") or "",
                "peso_atual": float(animal["current_weight"]),
                "peso_alvo": float(animal.get("target_weight") or 500),
                "arrobas": float(animal["arrobas"]),
            }
            for animal in alertas["prontos"]
        ],
        "estoque_baixo": [
            {
                "insumo_id": int(insumo["id"]),
                "nome": insumo["name"],
                "estoque_atual": float(insumo["current_stock"]),
                "estoque_minimo": float(insumo["min_stock"]),
                "unidade": insumo["unit"],
            }
            for insumo in check_low_stock()
        ],
        "baixo_desempenho": [
            {
                "animal_id": str(animal["id"]),
                "breed": animal.get("breed") or "",
                "lote_id": str(animal["lote_id"]) if animal.get("lote_id") is not None else None,
                "peso_atual": float(animal["current_weight"]),
                "gmd": float(animal["gmd"]),
                "meta_gmd": meta_gmd,
            }
            for animal in get_low_performance(meta_gmd)
        ],
    }


@app.post("/auth/login", response_model=TokenOutput)
@limiter.limit("5/5minutes")
def login(request: Request, data: LoginInput) -> TokenOutput:
    """Autentica usuário e retorna access_token JWT (15 min) e refresh_token (7 dias)."""
    user = authenticate_user(data.username, data.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuário ou senha inválidos.",
        )

    access_token = create_access_token(user)
    refresh_token = create_refresh_token(user["id"])

    return TokenOutput(
        access_token=access_token,
        token_type="bearer",
        expires_in=ACCESS_TOKEN_EXPIRE_SECONDS,
        refresh_token=refresh_token,
        user=UserSummary(
            id=user["id"],
            username=user["username"],
            name=user["name"],
            role=user["role"],
            organizacao_id=user.get("organizacao_id"),
            property_id=user.get("property_id"),
        ),
    )


@app.post("/auth/refresh", response_model=RefreshOutput)
def refresh(data: RefreshInput) -> RefreshOutput:
    """Emite um novo access_token usando um refresh token válido e não revogado."""
    user = verify_refresh_token(data.refresh_token)
    new_access_token = create_access_token(user)
    return RefreshOutput(
        access_token=new_access_token,
        token_type="bearer",
        expires_in=ACCESS_TOKEN_EXPIRE_SECONDS,
    )


@app.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(data: LogoutInput) -> Response:
    """Revoga o refresh token fornecido."""
    revoke_refresh_token(data.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/animais", response_model=list[AnimalSummary])
def list_animais(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
    skip: int = Query(0, ge=0, description="Número de registros a pular"),
    limit: int = Query(50, ge=1, le=500, description="Número máximo de registros"),
    status_filter: Optional[str] = Query("ativo", alias="status", description="Filtro de status do animal"),
    q: Optional[str] = Query(None, description="Substring do ID/brinco do animal"),
) -> list[dict[str, Any]]:
    """Lista animais cadastrados com filtros e paginação."""
    all_animals = get_all_animals(status=status_filter, id_contains=q)
    paginated = all_animals[skip : skip + limit]

    return [
        {
            "id": a["id"],
            "breed": a.get("breed"),
            "sex": a.get("sex"),
            "birth_date": a.get("birth_date"),
            "entry_weight": a.get("entry_weight"),
            "current_weight": a.get("current_weight"),
            "target_weight": a.get("target_weight"),
            "status": a.get("status"),
            "lote_id": a.get("lote_id"),
            "lot_name": a.get("lote_name"),
            "animal_uuid": a.get("uuid") or a.get("animal_uuid"),
        }
        for a in paginated
    ]


@app.get("/animais/{animal_id}", response_model=AnimalDetail)
def get_animal_detail(
    animal_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """Obtém detalhes do animal com métricas zootécnicas calculadas.

    Não filtra por status: um animal vendido/morto continua tendo ficha
    consultável (mesmo comportamento do `get_animal()` que o web usa) — só
    `GET /animais` (a listagem) filtra por status ativo por padrão.
    """
    item = get_animal(animal_id)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Animal não encontrado.",
        )

    gmd_recent = calculate_gmd(animal_id)
    gmd_total = calculate_gmd_total(item, get_weighings(animal_id))

    return {
        "id": item["id"],
        "breed": item.get("breed"),
        "sex": item.get("sex"),
        "birth_date": item.get("birth_date"),
        "entry_date": item.get("entry_date"),
        "entry_weight": item.get("entry_weight"),
        "current_weight": item.get("current_weight"),
        "target_weight": item.get("target_weight"),
        "status": item.get("status"),
        "lote_id": item.get("lote_id"),
        "lot_name": item.get("lote_name"),
        "fornecedor_id": item.get("fornecedor_id"),
        "fornecedor_name": item.get("fornecedor_name"),
        "animal_uuid": item.get("uuid") or item.get("animal_uuid"),
        "gmd_recent_kg_day": gmd_recent,
        "gmd_total_kg_day": gmd_total,
    }


@app.post("/animais/{animal_id}/pesagens", response_model=PesagemOutput, status_code=status.HTTP_201_CREATED)
def register_pesagem(
    animal_id: str,
    data: PesagemInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> Any:
    """Registra uma nova pesagem para o animal autenticado pelo operador."""
    def executar() -> dict[str, Any]:
        try:
            virou_peso_atual = add_weighing(WeighingCreate(
                animal_id=animal_id,
                weight=data.peso,
                weigh_date=data.data,
                operator=user.get("username", ""),
                method=data.method,
                notes=data.notes,
            ))
        except RevisaoNaoPermitida as exc:
            raise _erro_da_revisao(exc)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            )

        return {
            "status": "success",
            "message": (
                "Pesagem registrada com sucesso."
                if virou_peso_atual
                else "Pesagem registrada no histórico; o peso atual do animal foi mantido (há pesagem mais recente)."
            ),
            "animal_id": animal_id,
            "peso": data.peso,
            "data": data.data,
            "peso_atual_atualizado": virou_peso_atual,
        }

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/pesagens", data.model_dump(),
        response, status.HTTP_201_CREATED, executar,
    )


@app.post("/pesagens/importar-csv", response_model=ImportarPesagensOutput)
def importar_pesagens_csv(
    arquivo: UploadFile = File(...),
    confirmar: Optional[str] = Form(None),
    user: Annotated[dict[str, Any], Depends(get_current_user)] = None,
) -> dict[str, Any]:
    """Importa pesagens de um arquivo CSV/TXT do indicador da balança."""
    filename = arquivo.filename or ""
    lower_filename = filename.lower()
    if not (lower_filename.endswith(".csv") or lower_filename.endswith(".txt")):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Arquivo deve ter extensão .csv ou .txt.",
        )

    try:
        raw_bytes = arquivo.file.read()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Não foi possível ler o arquivo.",
        )

    if len(raw_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Arquivo vazio.",
        )

    if len(raw_bytes) > MAX_CSV_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Arquivo excede o tamanho máximo de 1 MB.",
        )

    try:
        texto = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            texto = raw_bytes.decode("latin-1")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Não foi possível decodificar o arquivo.",
            )

    no_rebanho = get_all_animal_ids(status="ativo") | get_all_animal_ids(status="carencia")
    resultado = parse_pesagens(texto, ids_conhecidos=no_rebanho, ja_registradas=pesagens_registradas())
    aceitas_raw = resultado["aceitas"]
    rejeitadas = resultado["rejeitadas"]
    total_linhas = resultado["total_linhas"]

    animal_ids = {linha["animal_id"] for linha in aceitas_raw}
    all_weighings = get_weighings_batch(animal_ids)
    hist: dict[str, list[dict[str, Any]]] = {}
    for a_id in animal_ids:
        hist[a_id] = [
            {"peso": w["weight"], "data": w["weigh_date"]}
            for w in all_weighings.get(a_id, [])
        ]

    aceitas_com_alertas = []
    for linha in sorted(aceitas_raw, key=lambda x: (x["animal_id"], x["data"])):
        alertas = avaliar_pesagem(linha["peso"], linha["data"], hist[linha["animal_id"]])
        altos = [a["mensagem"] for a in alertas if a.get("severidade") == "alta"]
        aceitas_com_alertas.append({
            "animal_id": str(linha["animal_id"]),
            "peso": float(linha["peso"]),
            "data": str(linha["data"]),
            "alertas": altos,
        })
        hist[linha["animal_id"]].insert(
            0, {"peso": linha["peso"], "data": linha["data"]}
        )

    should_confirm = str(confirmar).lower() in ("true", "1", "t", "yes")
    gravadas = 0

    if should_confirm and aceitas_com_alertas:
        operator = user.get("username", "") if user else ""
        notes = f"importado de {filename}" if filename else "importado de CSV"
        try:
            gravadas = importar_pesagens(aceitas_com_alertas, operator=operator, notes=notes)
        except RevisaoNaoPermitida as exc:
            raise _erro_da_revisao(exc)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    return {
        "total_linhas": total_linhas,
        "aceitas": aceitas_com_alertas,
        "rejeitadas": rejeitadas,
        "gravadas": gravadas,
    }


@app.get("/lotes", response_model=list[LoteSummary])
def list_lotes(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Lista piquetes/lotes cadastrados com capacidade e quantidade de animais ativos."""
    all_lotes = get_all_lotes()
    return [
        {
            "id": str(l["id"]),
            "nome": l.get("name") or "",
            "capacidade_ua": float(l["capacity_ua"]) if l.get("capacity_ua") is not None else None,
            "animais_ativos": int(l.get("animal_count") or 0),
        }
        for l in all_lotes
    ]


@app.post(
    "/lotes",
    response_model=LoteSummary,
    status_code=status.HTTP_201_CREATED,
)
def create_lote(
    data: CriarLoteInput,
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> dict[str, Any]:
    """Cria um novo piquete/lote."""
    if get_lote(data.id) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Lote {data.id} já existe.",
        )

    add_lote(
        LoteData(
            lote_id=data.id,
            name=data.nome,
            area_ha=data.area_ha,
            capacity_ua=data.capacidade_ua,
            notes=data.observacoes,
        )
    )

    return {
        "id": data.id,
        "nome": data.nome,
        "capacidade_ua": data.capacidade_ua,
        "animais_ativos": 0,
    }


@app.post(
    "/lotes/{lote_id}/perimetro",
    response_model=PerimetroOutput,
)
def salvar_perimetro_lote(
    lote_id: str,
    data: SalvarPerimetroInput,
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> dict[str, Any]:
    """Valida e grava o perímetro informado pelo cliente em EPSG:4326."""
    if get_lote(lote_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lote não encontrado.",
        )

    anel = [(longitude, latitude) for longitude, latitude in data.pontos]
    problemas = validar(anel)
    if problemas:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=problemas,
        )

    poligono_geojson = json.dumps(
        {
            "type": "Polygon",
            "coordinates": [[[longitude, latitude] for longitude, latitude in anel]],
        }
    )
    set_lote_poligono(lote_id, poligono_geojson)
    lote_atualizado = get_lote(lote_id)

    return {
        "ok": True,
        "area_ha": float(lote_atualizado["area_ha"]),
        "perimetro_m": perimetro_metros(anel),
    }


@app.post("/animais/movimentar", response_model=MovimentarOutput)
def movimentar_animais(
    data: MovimentarInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, list[str]]:
    """Transfere um ou mais animais para outro piquete (em lote)."""
    motivo = data.reason or "manejo"
    observacoes = data.notes or ""
    operador = user.get("username", "")

    def executar() -> dict[str, list[str]]:
        try:
            return move_animals_bulk(
                animal_ids=data.animal_ids,
                params=MovementParams(
                    to_lote_id=data.to_lote_id,
                    movement_date=data.movement_date,
                    reason=motivo,
                    operator=operador,
                    notes=observacoes,
                    from_lote_esperado=data.lote_origem_esperado,
                    origens_esperadas=data.origens_esperadas,
                )
            )
        except OrigemDivergente as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "codigo": "origem_divergente",
                    "mensagem": str(exc),
                    "lote_origem_esperado": exc.esperado,
                    "esperados": exc.esperados,
                    "divergentes": exc.divergentes,
                },
            )

    return executar_idempotente(
        idempotency_key, "/animais/movimentar", data.model_dump(),
        response, status.HTTP_200_OK, executar,
    )


@app.post("/animais/{animal_id}/fotos", response_model=PhotoUploadOutput, status_code=status.HTTP_201_CREATED)
def upload_animal_photo(
    animal_id: str,
    response: Response,
    data: Annotated[PhotoUploadInput, Depends()],
    user: Annotated[dict[str, Any], Depends(get_current_user)] = None,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, int]:
    """Envia uma foto do animal (JPEG ou PNG, até 5 MB)."""
    content_type = (data.arquivo.content_type or "").lower().strip()
    if content_type not in ALLOWED_PHOTO_MIMES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Tipo de arquivo não suportado. Aceitos: image/jpeg, image/png.",
        )

    content = data.arquivo.file.read()
    if len(content) > MAX_PHOTO_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE if hasattr(status, "HTTP_413_CONTENT_TOO_LARGE") else 413,
            detail="Arquivo excede o limite de 5 MB.",
        )

    mime = "image/jpeg" if content_type in ("image/jpeg", "image/jpg") else "image/png"
    operator = user.get("username", "") if user else ""

    def executar() -> dict[str, int]:
        try:
            add_photo(
                animal_id=animal_id,
                image_bytes=content,
                taken_date=data.taken_date,
                operator=operator,
            )
        except TipoNaoAceito as exc:
            raise _erro_da_evidencia(exc)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            )

        photos = get_photos(animal_id)
        if not photos:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Erro ao recuperar foto salva.")

        return {"id": photos[0]["id"]}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/fotos",
        {"sha256": hashlib.sha256(content).hexdigest(), "mime": mime, "taken_date": data.taken_date},
        response, status.HTTP_201_CREATED, executar,
    )


@app.get("/animais/{animal_id}/fotos", response_model=list[PhotoSummary])
def list_animal_photos(
    animal_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Lista metadados das fotos do animal (sem os bytes da imagem)."""
    animal = get_animal(animal_id)
    if animal is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Animal não encontrado.",
        )

    photos = get_photos(animal_id)
    return [
        {
            "id": p["id"],
            "taken_date": str(p["taken_date"]),
            "mime": p["mime"],
        }
        for p in photos
    ]


@app.get("/fotos/{photo_id}")
def get_photo_file(
    photo_id: int,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> Response:
    """Devolve a imagem binária da foto com Content-Type apropriado."""
    result = get_photo_image(photo_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Foto não encontrada.",
        )

    image_bytes, mime = result
    return Response(content=image_bytes, media_type=mime)


@app.get("/trato/pendentes", response_model=list[TratoPendenteOutput])
def list_tratos_pendentes(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Lista os itens de trato ativos e sua confirmação no período atual."""
    return [
        {
            "plano_id": plan["id"],
            "lote_id": str(plan["lote_id"]),
            "lote_nome": plan.get("lote_name") or "",
            "produto": plan["product_name"],
            "quantidade": float(plan["quantity"]),
            "unidade": plan["unit"],
            "frequencia": plan["frequency"],
            "insumo_id": plan.get("insumo_id"),
            "confirmado_no_periodo": plan["done_this_period"],
            "ultima_confirmacao": plan["last_check"],
        }
        for plan in get_pending_feedings(date.today())
    ]


@app.post("/trato/{plano_id}/confirmar", status_code=status.HTTP_201_CREATED)
def confirmar_trato(
    plano_id: int,
    data: ConfirmarTratoInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, bool]:
    """Confirma a execução de um item de trato ativo no dia de hoje."""
    today = date.today()
    plan = next(
        (item for item in get_pending_feedings(today) if item["id"] == plano_id),
        None,
    )
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item de trato não encontrado.",
        )

    check_data = FeedingCheckData(
        plan_id=plano_id,
        lote_id=plan["lote_id"],
        check_date=today.isoformat(),
        status=data.situacao,
        actual_quantity=data.quantidade_aplicada,
        operator=user.get("username", ""),
        notes=data.notas or "",
        deduct_stock=data.baixar_estoque,
        insumo_id=plan.get("insumo_id"),
        quantity_unit=plan["unit"],
    )
    try:
        add_feeding_check(check_data)
    except TratoJaConfirmado as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return {"ok": True}


@app.get("/protocolos", response_model=list[ProtocoloOutput])
def list_protocolos(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
    animal_id: Optional[str] = Query(
        None,
        description="Se informado, inclui dose_sugerida calculada para este animal "
                    "(services/sanidade.py::dose_for_animal — fixa ou proporcional ao "
                    "peso corrente, conforme o protocolo)",
    ),
) -> list[dict[str, Any]]:
    """Lista os protocolos sanitários ativos.

    Sem `animal_id`, `dose_sugerida` vem `null` em todos os itens — o cálculo depende
    do peso do animal (protocolos com `dose_ref_kg` são proporcionais ao peso, não uma
    dose fixa), então não há valor único a mostrar sem saber de quem.
    """
    animal = None
    if animal_id is not None:
        animal = get_animal(animal_id)
        if animal is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Animal não encontrado.",
            )

    return [
        {
            "id": protocolo["id"],
            "nome": protocolo["name"],
            "via": protocolo.get("route") or "",
            "carencia_dias": int(protocolo.get("withdrawal_days") or 0),
            "unidade_dose": protocolo.get("dose_unit") or "",
            "dose_sugerida": dose_for_animal(protocolo, animal) if animal is not None else None,
        }
        for protocolo in get_protocols(active_only=True)
    ]


@app.get("/animais/{animal_id}/medicamentos", response_model=MedicamentosOutput)
def list_medicamentos(
    animal_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """Lista aplicações e a maior data de carência ativa do animal."""
    if get_animal(animal_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Animal não encontrado.")
    carencia_ate = get_withdrawal_end(animal_id)
    aplicacoes = get_medications(animal_id)
    return {
        "carencia_ate": carencia_ate.isoformat() if carencia_ate is not None else None,
        "aplicacoes": [
            {
                "id": aplicacao["id"],
                "medicamento": aplicacao["medication_name"],
                "dose": float(aplicacao.get("dose") or 0),
                "unidade": aplicacao.get("unit") or "",
                "via": aplicacao.get("application_route") or "",
                "carencia_dias": int(aplicacao.get("withdrawal_days") or 0),
                "data": aplicacao["med_date"],
                "protocolo_id": aplicacao.get("protocol_id"),
                "principio_ativo": aplicacao.get("principio_ativo") or None,
                "lote": aplicacao.get("lote_produto") or None,
                "validade": aplicacao.get("validade_produto") or None,
                "piquete_id": aplicacao.get("lote_id") or None,
                "piquete": aplicacao.get("piquete_nome") or None,
            }
            for aplicacao in aplicacoes
        ],
    }


@app.post(
    "/animais/{animal_id}/medicamentos",
    response_model=CarenciaOutput,
    status_code=status.HTTP_201_CREATED,
)
def register_medicamento(
    animal_id: str,
    data: MedicamentoInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Optional[str]]:
    """Registra uma aplicação individual sem movimentar estoque."""
    def executar() -> dict[str, Optional[str]]:
        try:
            add_medication(MedicationData(
                animal_id=animal_id,
                medication_name=data.medicamento,
                dose=data.dose,
                unit=data.unidade,
                application_route=data.via,
                withdrawal_days=data.carencia_dias,
                med_date=data.data,
                applied_by=user.get("username", ""),
                insumo_id=None,
                notes=data.notas or "",
                protocol_id=data.protocolo_id,
                principio_ativo=data.principio_ativo or "",
                lote_produto=data.lote or "",
                validade_produto=data.validade or "",
            ))
        except (TratamentoInvalido, RevisaoNaoPermitida) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            )

        carencia_ate = get_withdrawal_end(animal_id)
        return {"carencia_ate": carencia_ate.isoformat() if carencia_ate is not None else None}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/medicamentos", data.model_dump(),
        response, status.HTTP_201_CREATED, executar,
    )


def _erro_da_revisao(exc: Exception) -> HTTPException:
    """Traduz os erros de cancelar/corrigir (aplicação, pesagem, movimentação). Nada foi gravado
    em nenhum deles."""
    if isinstance(exc, (AplicacaoNaoEncontrada, RegistroNaoEncontrado)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, AplicacaoJaCancelada):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "aplicacao_ja_cancelada", "mensagem": str(exc)})
    if isinstance(exc, RegistroJaCancelado):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "registro_ja_cancelado", "mensagem": str(exc)})
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


def _peso_atual(animal_id: str) -> Optional[float]:
    animal = get_animal(animal_id)
    return float(animal["current_weight"]) if animal and animal.get("current_weight") is not None else None


@app.get("/animais/{animal_id}/pesagens", response_model=list[PesagemRegistroOutput])
def list_pesagens(
    animal_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
    limite: int = Query(default=50, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Pesagens vigentes do animal, da mais recente à mais antiga (com o id para corrigir ou cancelar)."""
    if get_animal(animal_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Animal não encontrado.")
    vigentes = [w for w in get_weighing_history(animal_id) if not w["cancelada_em"]]
    return [
        {
            "id": w["id"],
            "data": str(w["weigh_date"])[:10],
            "peso": float(w["weight"]),
            "method": w.get("method") or "pesado",
            "notes": w.get("notes") or None,
            "revisavel": (w.get("operator") or "") != "Cadastro",
        }
        for w in vigentes[:limite]
    ]


@app.post("/animais/{animal_id}/pesagens/{pesagem_id}/cancelar", response_model=RevisaoPesagemOutput)
def cancelar_pesagem_api(
    animal_id: str,
    pesagem_id: int,
    data: CancelarRegistroInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Cancela uma pesagem lançada por engano; o peso atual volta ao da pesagem vigente anterior."""
    def executar() -> dict[str, Any]:
        try:
            cancelar_pesagem(pesagem_id, data.motivo, user.get("username", ""),
                             origem="app", animal_id=animal_id)
        except (RegistroNaoEncontrado, RegistroJaCancelado, RevisaoNaoPermitida) as exc:
            raise _erro_da_revisao(exc)
        return {"peso_atual": _peso_atual(animal_id), "pesagem_id": None}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/pesagens/{pesagem_id}/cancelar",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


@app.post("/animais/{animal_id}/pesagens/{pesagem_id}/corrigir", response_model=RevisaoPesagemOutput)
def corrigir_pesagem_api(
    animal_id: str,
    pesagem_id: int,
    data: CorrigirPesagemInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Corrige uma pesagem: a original é cancelada e a certa é gravada, ligada a ela."""
    def executar() -> dict[str, Any]:
        try:
            r = corrigir_pesagem(
                pesagem_id,
                WeighingCreate(animal_id=animal_id, weight=data.peso, weigh_date=data.data,
                               operator="", method=data.method, notes=data.notes),
                data.motivo, user.get("username", ""), origem="app")
        except (RegistroNaoEncontrado, RegistroJaCancelado, RevisaoNaoPermitida) as exc:
            raise _erro_da_revisao(exc)
        return {"peso_atual": _peso_atual(animal_id), "pesagem_id": r["nova"]}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/pesagens/{pesagem_id}/corrigir",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


@app.get("/animais/{animal_id}/movimentacoes", response_model=list[MovimentacaoRegistroOutput])
def list_movimentacoes(
    animal_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
    limite: int = Query(default=50, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Movimentações vigentes do animal, da mais recente à mais antiga. Só a última, e só enquanto
    o animal está no piquete de destino dela, vem com `revisavel` verdadeiro."""
    if get_animal(animal_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Animal não encontrado.")
    revisavel = movimentacao_revisavel(animal_id)
    return [
        {
            "id": m["id"],
            "de": m.get("from_lote_id"),
            "para": m["to_lote_id"],
            "data": str(m["movement_date"])[:10],
            "motivo": m.get("reason"),
            "revisavel": revisavel is not None and revisavel["id"] == m["id"],
        }
        for m in get_movements(animal_id, limite)
    ]


@app.post("/animais/{animal_id}/movimentacoes/{movimentacao_id}/cancelar",
          response_model=RevisaoMovimentacaoOutput)
def cancelar_movimentacao_api(
    animal_id: str,
    movimentacao_id: int,
    data: CancelarRegistroInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Cancela a última movimentação do animal e o devolve ao piquete de origem."""
    def executar() -> dict[str, Any]:
        try:
            r = cancelar_movimentacao(movimentacao_id, data.motivo, user.get("username", ""),
                                      origem="app", animal_id=animal_id)
        except (RegistroNaoEncontrado, RegistroJaCancelado, RevisaoNaoPermitida) as exc:
            raise _erro_da_revisao(exc)
        return {"lote_atual": r["devolvido_a"], "movimentacao_id": None}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/movimentacoes/{movimentacao_id}/cancelar",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


@app.post("/animais/{animal_id}/movimentacoes/{movimentacao_id}/corrigir",
          response_model=RevisaoMovimentacaoOutput)
def corrigir_movimentacao_api(
    animal_id: str,
    movimentacao_id: int,
    data: CorrigirMovimentacaoInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Corrige a última movimentação: o animal volta à origem e vai ao destino certo."""
    def executar() -> dict[str, Any]:
        try:
            r = corrigir_movimentacao(
                movimentacao_id,
                MovementParams(to_lote_id=data.to_lote_id, movement_date=data.movement_date,
                               reason=data.reason or "manejo", operator="", notes=data.notes or ""),
                data.motivo, user.get("username", ""), animal_id=animal_id, origem="app")
        except (RegistroNaoEncontrado, RegistroJaCancelado, RevisaoNaoPermitida) as exc:
            raise _erro_da_revisao(exc)
        return {"lote_atual": data.to_lote_id, "movimentacao_id": r["nova"]}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/movimentacoes/{movimentacao_id}/corrigir",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


@app.post(
    "/animais/{animal_id}/medicamentos/{aplicacao_id}/cancelar",
    response_model=RevisaoAplicacaoOutput,
)
def cancelar_aplicacao(
    animal_id: str,
    aplicacao_id: int,
    data: CancelarAplicacaoInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Cancela uma aplicação registrada por engano. O registro fica, com motivo e autor."""
    def executar() -> dict[str, Any]:
        try:
            cancelar_medicamento(aplicacao_id, data.motivo, user.get("username", ""),
                                 origem="app", animal_id=animal_id)
        except (AplicacaoNaoEncontrada, AplicacaoJaCancelada, TratamentoInvalido) as exc:
            raise _erro_da_revisao(exc)
        carencia_ate = get_withdrawal_end(animal_id)
        return {"carencia_ate": carencia_ate.isoformat() if carencia_ate is not None else None,
                "aplicacao_id": None}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/medicamentos/{aplicacao_id}/cancelar",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


@app.post(
    "/animais/{animal_id}/medicamentos/{aplicacao_id}/corrigir",
    response_model=RevisaoAplicacaoOutput,
)
def corrigir_aplicacao(
    animal_id: str,
    aplicacao_id: int,
    data: CorrigirAplicacaoInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Corrige uma aplicação: a original é cancelada e a certa é gravada, ligada a ela."""
    def executar() -> dict[str, Any]:
        try:
            r = corrigir_medicamento(
                aplicacao_id,
                MedicationData(
                    animal_id=animal_id,
                    medication_name=data.medicamento,
                    dose=data.dose,
                    unit=data.unidade,
                    application_route=data.via,
                    withdrawal_days=data.carencia_dias,
                    med_date=data.data,
                    applied_by=user.get("username", ""),
                    insumo_id=None,
                    notes=data.notas or "",
                    protocol_id=data.protocolo_id,
                    principio_ativo=data.principio_ativo or "",
                    lote_produto=data.lote or "",
                    validade_produto=data.validade or "",
                ),
                data.motivo, user.get("username", ""), origem="app")
        except (AplicacaoNaoEncontrada, AplicacaoJaCancelada, TratamentoInvalido,
                RevisaoNaoPermitida) as exc:
            raise _erro_da_revisao(exc)
        carencia_ate = get_withdrawal_end(animal_id)
        return {"carencia_ate": carencia_ate.isoformat() if carencia_ate is not None else None,
                "aplicacao_id": r["nova"]}

    return executar_idempotente(
        idempotency_key, f"/animais/{animal_id}/medicamentos/{aplicacao_id}/corrigir",
        data.model_dump(), response, status.HTTP_200_OK, executar,
    )


def _erro_da_vacinacao(exc: Exception) -> HTTPException:
    """Traduz os erros da vacinação contra brucelose. Em todos, nada foi gravado."""
    if isinstance(exc, VacinacaoNaoEncontrada):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, EstadoDaVacinacao):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "estado_da_vacinacao", "mensagem": str(exc)})
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


def _propriedade_dos_animais(animal_ids: list[str]) -> str:
    """A propriedade do primeiro animal; vazio se não houver animal (o repositório recusa)."""
    if not animal_ids:
        return ""
    animal = get_animal(animal_ids[0])
    if animal is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"Animal não encontrado: {animal_ids[0]}.")
    if not animal.get("property_id"):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"O animal {animal_ids[0]} não tem propriedade.")
    return str(animal["property_id"])


def _vacinacao_para_saida(v: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(v["id"]),
        "property_id": str(v["property_id"]),
        "propriedade": v["property_nome"],
        "data": str(v["vacinado_em"]),
        "produto": v["produto"],
        "lote": v.get("lote_produto") or None,
        "validade": str(v["validade_produto"]) if v.get("validade_produto") else None,
        "dose": float(v.get("dose") or 0),
        "unidade": v.get("unidade") or "",
        "via": v.get("via") or "",
        "veterinario_nome": v["veterinario_nome"],
        "veterinario_crmv": v.get("veterinario_crmv") or None,
        "veterinario_uf": v.get("veterinario_uf") or None,
        "n_animais": int(v.get("n_animais") or 0),
        "status_oficial": v["status_oficial"],
        "referencia_atestado": v.get("referencia_atestado") or None,
        "justificativa_excecao": v.get("justificativa_excecao") or None,
        "prazo_sda": str(v["prazo_sda"]) if v.get("prazo_sda") else None,
        "situacao_prazo": v["situacao_prazo"],
        "cancelada": bool(v.get("cancelada_em")),
        "motivo_cancelamento": v.get("motivo_cancelamento") or None,
    }


@app.post(
    "/vacinacoes-brucelose",
    response_model=VacinacaoRegistradaOutput,
    status_code=status.HTTP_201_CREATED,
)
def registrar_vacinacao_brucelose(
    data: VacinacaoBruceloseInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Registra o ato de vacinação e a aplicação de cada animal, na mesma transação.

    O AgroTop não registra nada no SDA: o ato nasce `pendente_sda`, e só uma pessoa o confirma.
    """
    def executar() -> dict[str, Any]:
        property_id = data.property_id or _propriedade_dos_animais(data.animal_ids)
        try:
            r = vacinacao_brucelose.registrar(NovaVacinacao(
                property_id=property_id,
                vacinado_em=data.data,
                animal_ids=data.animal_ids,
                produto=data.produto,
                veterinario_nome=data.veterinario_nome,
                veterinario_crmv=data.veterinario_crmv or "",
                veterinario_uf=data.veterinario_uf or "",
                lote_produto=data.lote or "",
                validade_produto=data.validade or "",
                dose=data.dose,
                unidade=data.unidade,
                via=data.via,
                insumo_id=data.insumo_id,
                operator=user.get("username", ""),
                notes=data.notas or "",
            ))
        except (VacinacaoInvalida, TratamentoInvalido) as exc:
            raise _erro_da_vacinacao(exc)
        return {"id": r["id"], "n": r["n"], "prazo_sda": r["prazo_sda"], "avisos": r["avisos"]}

    return executar_idempotente(
        idempotency_key, "/vacinacoes-brucelose", data.model_dump(),
        response, status.HTTP_201_CREATED, executar,
    )


@app.get("/vacinacoes-brucelose", response_model=list[VacinacaoBruceloseOutput])
def list_vacinacoes_brucelose(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
    incluir_canceladas: bool = Query(False, description="Inclui os atos cancelados"),
) -> list[dict[str, Any]]:
    """Os atos de vacinação, do mais recente ao mais antigo, com o estado do registro no SDA."""
    return [_vacinacao_para_saida(v) for v in vacinacao_brucelose.listar(incluir_canceladas)]


@app.get("/vacinacoes-brucelose/{vacinacao_id}", response_model=VacinacaoBruceloseDetalheOutput)
def get_vacinacao_brucelose(
    vacinacao_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """Um ato com a ficha dos animais (brinco, identificador oficial, registro genealógico)."""
    try:
        ato = vacinacao_brucelose.obter(vacinacao_id)
    except VacinacaoNaoEncontrada as exc:
        raise _erro_da_vacinacao(exc)
    return {
        **_vacinacao_para_saida(ato),
        "animais": [
            {"brinco": str(a["brinco"]),
             "identificador_oficial": a.get("identificador_oficial") or None,
             "registro_genealogico": a.get("registro_genealogico") or None}
            for a in vacinacao_brucelose.animais_da_vacinacao(vacinacao_id)
        ],
    }


@app.post("/vacinacoes-brucelose/{vacinacao_id}/confirmar-sda", response_model=StatusOficialOutput)
def confirmar_vacinacao_sda(
    vacinacao_id: str,
    data: ConfirmarRegistroSdaInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Marca o ato como registrado no SDA. Só por confirmação de uma pessoa, com a referência do
    atestado emitido pelo SDA; o AgroTop nunca infere isso."""
    def executar() -> dict[str, Any]:
        try:
            return vacinacao_brucelose.confirmar_registro_sda(
                vacinacao_id, data.referencia, user.get("username", ""))
        except VacinacaoInvalida as exc:
            raise _erro_da_vacinacao(exc)

    resultado = executar_idempotente(
        idempotency_key, f"/vacinacoes-brucelose/{vacinacao_id}/confirmar-sda", data.model_dump(),
        response, status.HTTP_200_OK, executar,
    )
    return {"status_oficial": resultado["status_oficial"]}


@app.post("/vacinacoes-brucelose/{vacinacao_id}/excecao-sda", response_model=StatusOficialOutput)
def excecao_vacinacao_sda(
    vacinacao_id: str,
    data: ExcecaoSdaInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Fecha a pendência sem registro no SDA, com justificativa escrita."""
    def executar() -> dict[str, Any]:
        try:
            return vacinacao_brucelose.registrar_excecao(
                vacinacao_id, data.justificativa, user.get("username", ""))
        except VacinacaoInvalida as exc:
            raise _erro_da_vacinacao(exc)

    resultado = executar_idempotente(
        idempotency_key, f"/vacinacoes-brucelose/{vacinacao_id}/excecao-sda", data.model_dump(),
        response, status.HTTP_200_OK, executar,
    )
    return {"status_oficial": resultado["status_oficial"]}


@app.post("/vacinacoes-brucelose/{vacinacao_id}/cancelar", response_model=OkOutput)
def cancelar_vacinacao_brucelose(
    vacinacao_id: str,
    data: CancelarRegistroInput,
    user: Annotated[dict[str, Any], Depends(exigir_admin)],
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Cancela o ato e cada aplicação (o registro fica, com motivo e autor). Só antes do registro
    no SDA: depois, o cancelamento é feito no próprio SDA (409)."""
    def executar() -> dict[str, Any]:
        try:
            vacinacao_brucelose.cancelar(vacinacao_id, data.motivo, user.get("username", ""))
        except (VacinacaoInvalida, RevisaoNaoPermitida) as exc:
            raise _erro_da_vacinacao(exc)
        return {"ok": True}

    return executar_idempotente(
        idempotency_key, f"/vacinacoes-brucelose/{vacinacao_id}/cancelar", data.model_dump(),
        response, status.HTTP_200_OK, executar,
    )


def _erro_da_evidencia(exc: Exception) -> HTTPException:
    """Traduz a recusa de um arquivo de evidência. Em todas, nada foi gravado."""
    if isinstance(exc, EvidenciaGrandeDemais):
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, TipoNaoAceito):
        return HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc))
    if isinstance(exc, EvidenciaVazia):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@app.post(
    "/vacinacoes-brucelose/{vacinacao_id}/atestados",
    response_model=EvidenciaOutput,
    status_code=status.HTTP_201_CREATED,
)
def anexar_atestado_brucelose(
    vacinacao_id: str,
    response: Response,
    data: Annotated[AtestadoUploadInput, Depends()],
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Anexa o atestado (PDF, JPEG ou PNG, até 5 MB) ao ato, guardado no banco com o SHA-256.

    O tipo vem do conteúdo do arquivo, não do que o cliente declara. Anexar NÃO muda o estado
    oficial: o registro no SDA continua sendo confirmado por uma pessoa. O mesmo arquivo de novo
    devolve o que já existe (`ja_existia`)."""
    # Lê no máximo o teto + 1 byte: arquivo maior é recusado sem carregar tudo na memória.
    conteudo = data.arquivo.file.read(LIMITE_EVIDENCIA + 1)
    nome = data.arquivo.filename

    def executar() -> dict[str, Any]:
        try:
            return vacinacao_brucelose.anexar_atestado(
                vacinacao_id, conteudo, nome, user.get("username", ""))
        except EvidenciaInvalida as exc:
            raise _erro_da_evidencia(exc)
        except VacinacaoInvalida as exc:
            raise _erro_da_vacinacao(exc)

    return executar_idempotente(
        idempotency_key, f"/vacinacoes-brucelose/{vacinacao_id}/atestados",
        {"sha256": hashlib.sha256(conteudo).hexdigest(), "nome": nome or ""},
        response, status.HTTP_201_CREATED, executar,
    )


@app.get("/vacinacoes-brucelose/{vacinacao_id}/atestados", response_model=list[EvidenciaResumoOutput])
def listar_atestados_brucelose(
    vacinacao_id: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Os atestados do ato (sem os bytes), do mais recente ao mais antigo."""
    try:
        return vacinacao_brucelose.atestados(vacinacao_id)
    except VacinacaoInvalida as exc:
        raise _erro_da_vacinacao(exc)


@app.get("/vacinacoes-brucelose/{vacinacao_id}/atestados/{evidencia_id}")
def baixar_atestado_brucelose(
    vacinacao_id: str,
    evidencia_id: int,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> Response:
    """O arquivo do atestado, byte a byte. Só sai pelo ato a que pertence (404 por outro)."""
    arquivo = vacinacao_brucelose.arquivo_do_atestado(vacinacao_id, evidencia_id)
    if arquivo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Atestado não encontrado.")
    nome = arquivo["nome_arquivo"] or f"atestado-{evidencia_id}"
    ascii_nome = nome.encode("ascii", "ignore").decode() or f"atestado-{evidencia_id}"
    return Response(
        content=arquivo["conteudo"], media_type=arquivo["mime"],
        headers={"Content-Disposition":
                 f'attachment; filename="{ascii_nome}"; filename*=UTF-8\'\'{quote(nome)}'},
    )


@app.get("/dispositivos/{codigo_visual}", response_model=DispositivoOutput)
def get_dispositivo(
    codigo_visual: str,
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """Busca dispositivo ativo pelo código visual e lista transições permitidas."""
    dispositivo = por_codigo(codigo_visual)
    if dispositivo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dispositivo não encontrado.",
        )

    atual = dispositivo["status"]
    transicoes = []
    for e in estados():
        if e != atual:
            t = transicao_permitida(atual, e)
            if t["permitida"] or t.get("exige_autorizacao"):
                transicoes.append({
                    "para": e,
                    "exige_motivo": bool(t.get("exige_motivo")),
                    "exige_autorizacao": bool(t.get("exige_autorizacao")),
                })

    return {
        "id": str(dispositivo["id"]),
        "codigo_visual": dispositivo["codigo_visual"],
        "tipo": dispositivo["tipo"],
        "status": dispositivo["status"],
        "lote": dispositivo.get("lote"),
        "transicoes_permitidas": transicoes,
    }


@app.post(
    "/dispositivos/{id}/status",
    response_model=MudarStatusDispositivoOutput,
)
def change_dispositivo_status(
    id: str,
    data: MudarStatusDispositivoInput,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> Any:
    """Muda o estado do dispositivo passando pela máquina de estados."""
    usuario = user.get("username") or user.get("name") or ""
    r = mudar_status(
        id,
        data.novo_status,
        motivo=data.motivo or "",
        usuario=usuario,
        tem_autorizacao=False,
    )
    if not r.get("ok"):
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content=r)
    return {"ok": True, "de": r["de"], "para": r["para"]}


@app.get(
    "/recomendacoes",
    response_model=list[RecomendacaoItem],
    summary="Recomendações técnicas do motor de regras",
    tags=["Alertas"],
)
def get_recomendacoes(
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> list[dict[str, Any]]:
    """Exponibiliza as recomendações avaliadas pelo motor de regras."""
    contexto = contexto_recomendacoes()
    return avaliar_recomendacoes(contexto)


@app.get(
    "/estoque",
    response_model=list[InsumoInventarioOutput],
    summary="Inventário de estoque",
    tags=["Estoque"],
)
def get_estoque(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Retorna o inventário completo de insumos com status e valor total."""
    return inventario_estoque()


@app.get(
    "/estoque/previsao",
    response_model=list[PrevisaoEstoqueOutput],
    summary="Previsão de ruptura de estoque",
    tags=["Estoque"],
)
def get_estoque_previsao(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[dict[str, Any]]:
    """Retorna a previsão de ruptura para cada insumo."""
    return previsao_estoque()


@app.get(
    "/relatorios/inventario",
    response_model=list[RelatorioInventarioItemOutput],
    summary="Relatório de inventário completo do rebanho",
    tags=["Relatórios"],
)
def get_relatorio_inventario(
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> list[dict[str, Any]]:
    """Retorna inventário com dados zootécnicos e regulatórios."""
    animals = get_all_animals(status=None)
    if not animals:
        return []
    a_ids = [str(a["id"]) for a in animals]
    gmd_batch = calculate_gmd_bulk(a_ids)
    wd_batch = get_withdrawal_end_batch(a_ids)

    itens = []
    for a in animals:
        aid = str(a["id"])
        gmd = gmd_batch.get(aid)
        wd = wd_batch.get(aid)
        if hasattr(wd, "isoformat"):
            carencia_str = wd.isoformat()
        elif wd:
            carencia_str = str(wd)
        else:
            carencia_str = None

        current_wt = float(a.get("current_weight") or 0.0)
        entry_wt = float(a.get("entry_weight") or 0.0)
        ganho = round(current_wt - entry_wt, 1)
        arrobas = float(kg_to_arrobas(current_wt))

        categoria = get_age_category(a.get("birth_date"))
        idade_disp = get_age_display(a)

        origem = a.get("age_source") or "propriedade"
        if origem not in AGE_SOURCES:
            origem = "propriedade"

        itens.append({
            "id": aid,
            "raca": a.get("breed") or None,
            "sexo": a.get("sex") or None,
            "categoria_idade": categoria,
            "idade_display": idade_disp,
            "data_nascimento": a.get("birth_date") or None,
            "nascimento_estimado": bool(a.get("birth_estimated")),
            "origem_idade": origem,
            "data_entrada": str(a.get("entry_date") or ""),
            "peso_entrada_kg": entry_wt,
            "peso_atual_kg": current_wt,
            "ganho_kg": ganho,
            "arrobas_atuais": arrobas,
            "gmd_kg_dia": gmd,
            "status": str(a.get("status") or ""),
            "lote_id": str(a["lote_id"]) if a.get("lote_id") else None,
            "fornecedor": a.get("fornecedor_name") or None,
            "nf": a.get("nf_number") or None,
            "gta": a.get("gta_number") or None,
            "carencia_ate": carencia_str,
        })
    return itens


@app.get(
    "/relatorios/pesagens",
    response_model=list[RelatorioPesagemItemOutput],
    summary="Relatório de histórico de pesagens",
    tags=["Relatórios"],
)
def get_relatorio_pesagens(
    _user: Annotated[dict[str, Any], Depends(exigir_admin)],
) -> list[dict[str, Any]]:
    """Retorna o histórico de pesagens ordenado por data."""
    raw = get_all_weighings()
    itens = []
    for w in raw:
        itens.append({
            "animal_id": str(w["animal_id"]),
            "data": str(w["weigh_date"]),
            "peso_kg": float(w["weight"]),
            "metodo": str(w.get("method") or "pesado"),
            "lote_id": str(w["lote_id"]) if w.get("lote_id") else None,
            "operador": w.get("operator") or None,
            "observacoes": w.get("notes") or None,
        })
    return itens
