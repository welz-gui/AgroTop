"""Modelos Pydantic (schemas) da API Backend AgroTop."""

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal, Optional, Union
from fastapi import File, Form, UploadFile
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic_core import PydanticCustomError

# As mensagens vão para a tela do app (item recusado), por isso em português.


def _data_iso(valor: str) -> str:
    try:
        if date.fromisoformat(valor).isoformat() == valor:
            return valor
    except ValueError:
        pass
    raise PydanticCustomError("data_invalida", "Data inválida: use o formato AAAA-MM-DD.")


def _nao_futura(valor: str) -> str:
    if valor > date.today().isoformat():
        raise PydanticCustomError("data_futura", "A data não pode ser futura.")
    return valor


def _entre(nome: str, minimo: int, maximo: int) -> AfterValidator:
    """Faixa fechada. `NaN` e infinito também ficam de fora."""
    def confere(valor):
        if not minimo <= valor <= maximo:
            raise PydanticCustomError(
                "fora_da_faixa", "{nome} deve estar entre {minimo} e {maximo}.",
                {"nome": nome, "minimo": minimo, "maximo": maximo})
        return valor
    return AfterValidator(confere)


DataISO = Annotated[str, AfterValidator(_data_iso)]
DataJaOcorrida = Annotated[DataISO, AfterValidator(_nao_futura)]


class LoginInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    username: str = Field(..., min_length=1, description="Nome de usuário")
    password: str = Field(..., min_length=1, description="Senha")


class UserSummary(BaseModel):
    id: int
    username: str
    name: str
    role: str
    organizacao_id: Optional[str] = None
    property_id: Optional[str] = None


class TokenOutput(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str
    user: UserSummary


class RefreshInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    refresh_token: str = Field(..., min_length=1, description="Refresh token para renovação")


class RefreshOutput(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class LogoutInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    refresh_token: str = Field(..., min_length=1, description="Refresh token a revogar")


class AnimalSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # `animals` não tem coluna `tag` nem `name` (o brinco já É o `id`) — não
    # exponha campo que sempre vem nulo, é contrato enganoso pra quem
    # implementar o mobile depois.
    id: Union[str, int]
    breed: Optional[str] = None
    sex: Optional[str] = None
    birth_date: Optional[str] = None
    entry_weight: Optional[float] = None
    current_weight: Optional[float] = None
    target_weight: Optional[float] = None
    status: Optional[str] = None
    lote_id: Optional[Union[str, int]] = None
    lot_name: Optional[str] = None
    animal_uuid: Optional[str] = None


class AnimalDetail(AnimalSummary):
    entry_date: Optional[str] = None
    fornecedor_id: Optional[int] = None
    fornecedor_name: Optional[str] = None
    gmd_recent_kg_day: Optional[float] = None
    gmd_total_kg_day: Optional[float] = None


class PesagemInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    # Mesmo teto do formulário da web.
    peso: Annotated[float, _entre("Peso (kg)", 0, 2000)] = Field(
        ..., gt=0, description="Peso em quilogramas (deve ser > 0)")
    data: DataJaOcorrida = Field(..., description="Data da pesagem no formato YYYY-MM-DD")
    method: str = Field(default="pesado", description="Método da pesagem (ex: pesado, estimado, fita)")
    notes: str = Field(default="", description="Observações opcionais")


class PesagemOutput(BaseModel):
    status: str = "success"
    message: str
    animal_id: Union[str, int]
    peso: float
    data: str
    # False quando a pesagem é mais antiga que a última (fila offline): entra no
    # histórico, mas não vira o peso atual. Default True p/ respostas guardadas antes do campo.
    peso_atual_atualizado: bool = True


class PesagemRegistroOutput(BaseModel):
    """Uma pesagem vigente do animal. `revisavel` é falso na pesagem de entrada (faz parte do cadastro)."""

    id: int
    data: str
    peso: float
    method: str = "pesado"
    notes: Optional[str] = None
    revisavel: bool = True


class MovimentacaoRegistroOutput(BaseModel):
    """Uma movimentação vigente do animal. `revisavel` só é verdadeiro na última, enquanto o
    animal está no piquete de destino dela."""

    id: int
    de: Optional[str] = None
    para: str
    data: str
    motivo: Optional[str] = None
    revisavel: bool = False


class CancelarRegistroInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    motivo: str


class CorrigirPesagemInput(PesagemInput):
    """A pesagem como deveria ter sido registrada, mais o motivo da correção."""

    motivo: str


class CorrigirMovimentacaoInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    to_lote_id: str = Field(..., min_length=1, description="Piquete de destino correto")
    movement_date: DataJaOcorrida = Field(..., description="Data da movimentação no formato AAAA-MM-DD")
    reason: Optional[str] = Field(default="manejo")
    notes: Optional[str] = Field(default="")
    motivo: str


class RevisaoPesagemOutput(BaseModel):
    peso_atual: Optional[float] = None
    # Id da pesagem que passou a valer (correção); nulo no cancelamento.
    pesagem_id: Optional[int] = None


class RevisaoMovimentacaoOutput(BaseModel):
    lote_atual: Optional[str] = None
    # Id da movimentação que passou a valer (correção); nulo no cancelamento.
    movimentacao_id: Optional[int] = None


class LoteSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    nome: str
    capacidade_ua: Optional[float] = None
    animais_ativos: int


class CriarLoteInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(..., min_length=1, description="Identificador do lote/piquete (ex: P07)")
    nome: str = Field(..., min_length=1, description="Nome do piquete/lote")
    area_ha: float = Field(..., ge=0, description="Área em hectares (>= 0)")
    capacidade_ua: float = Field(..., ge=0, description="Capacidade em UA (>= 0)")
    observacoes: str = Field(default="", description="Observações opcionais")


class SalvarPerimetroInput(BaseModel):
    pontos: list[tuple[float, float]] = Field(
        ..., description="Vértices [longitude, latitude] do perímetro"
    )


class PerimetroOutput(BaseModel):
    ok: bool
    area_ha: float
    perimetro_m: float


class MovimentarInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    animal_ids: list[str] = Field(..., min_length=1, description="Lista de IDs dos animais a movimentar")
    to_lote_id: str = Field(..., min_length=1, description="ID do piquete de destino")
    movement_date: DataJaOcorrida = Field(..., description="Data da movimentação no formato AAAA-MM-DD")
    reason: Optional[str] = Field(default="manejo", description="Motivo da movimentação (default: manejo)")
    notes: Optional[str] = Field(default="", description="Observações opcionais")
    lote_origem_esperado: Optional[str] = Field(
        default=None,
        description=(
            "Piquete em que o operador viu os animais. Se algum já estiver em outro (e não no destino), "
            "nada é movido e a API responde 409 com a divergência. Omitido = não confere."
        ),
    )
    origens_esperadas: Optional[dict[str, str]] = Field(
        default=None,
        description=(
            "Para seleção com piquetes de origem diferentes: animal → piquete em que o operador o viu. "
            "Vale no lugar de lote_origem_esperado para os animais listados. Divergência em qualquer um "
            "recusa o lote inteiro (409), sem mover ninguém."
        ),
    )


class MovimentarOutput(BaseModel):
    movidos: list[str]
    ja_no_destino: list[str]
    erros: list[str]


class PhotoSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    taken_date: str
    mime: str


@dataclass
class PhotoUploadInput:
    arquivo: UploadFile = File(..., description="Arquivo da foto do animal (JPEG ou PNG, até 5 MB)")
    taken_date: Optional[str] = Form(None, description="Data em que a foto foi tirada")


@dataclass
class AtestadoUploadInput:
    arquivo: UploadFile = File(..., description="Atestado em PDF, JPEG ou PNG, até 5 MB")


class EvidenciaOutput(BaseModel):
    id: int
    sha256: str
    mime: str
    tamanho_bytes: int
    ja_existia: bool


class EvidenciaResumoOutput(BaseModel):
    id: int
    tipo: str
    mime: str
    nome_arquivo: Optional[str] = None
    tamanho_bytes: int
    sha256: str
    enviado_por: Optional[str] = None
    enviado_em: Optional[str] = None


class PhotoUploadOutput(BaseModel):
    id: int


class ProtocoloOutput(BaseModel):
    id: int
    nome: str
    via: str
    carencia_dias: int
    unidade_dose: str
    dose_sugerida: Optional[float] = None


class MedicamentoInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    medicamento: str
    dose: Annotated[float, _entre("Dose", 0, 100_000)]
    unidade: str
    via: str
    carencia_dias: Annotated[int, _entre("Carência (dias)", 0, 3650)]
    data: DataISO
    protocolo_id: Optional[int] = None
    notas: Optional[str] = None
    # Produto aplicado (opcionais). Validade AAAA-MM-DD anterior à data é recusada (422).
    principio_ativo: Optional[str] = None
    lote: Optional[str] = None
    validade: Optional[str] = None


class CancelarAplicacaoInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    motivo: str


class CorrigirAplicacaoInput(MedicamentoInput):
    """A aplicação como deveria ter sido registrada, mais o motivo da correção."""

    motivo: str


class RevisaoAplicacaoOutput(BaseModel):
    carencia_ate: Optional[str] = None
    # Id da aplicação que passou a valer (correção); nulo no cancelamento.
    aplicacao_id: Optional[int] = None


class AplicacaoMedicamentoOutput(BaseModel):
    id: int
    medicamento: str
    dose: float
    unidade: str
    via: str
    carencia_dias: int
    data: str
    protocolo_id: Optional[int] = None
    principio_ativo: Optional[str] = None
    lote: Optional[str] = None
    validade: Optional[str] = None
    # Piquete do animal na data da aplicação. Nulo nas aplicações anteriores à migration 0039.
    piquete_id: Optional[str] = None
    piquete: Optional[str] = None


class MedicamentosOutput(BaseModel):
    carencia_ate: Optional[str] = None
    aplicacoes: list[AplicacaoMedicamentoOutput]


class CarenciaOutput(BaseModel):
    carencia_ate: Optional[str] = None


class VacinacaoBruceloseInput(BaseModel):
    """O ato de vacinação contra brucelose: um grupo de fêmeas, uma vacina, um veterinário."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    animal_ids: list[str]
    # AAAA-MM-DD. É a data do ato no curral: a de sincronização nunca a substitui.
    data: str
    produto: str
    veterinario_nome: str
    veterinario_crmv: Optional[str] = None
    veterinario_uf: Optional[str] = None
    lote: Optional[str] = None
    validade: Optional[str] = None
    dose: float = 2.0
    unidade: str = "ml"
    via: str = "Subcutânea"
    # Sem ela, vale a propriedade do primeiro animal; animal de outra propriedade é recusado (422).
    property_id: Optional[str] = None
    # Com ele, baixa do estoque (como na web). O app não envia.
    insumo_id: Optional[int] = None
    notas: Optional[str] = None


class VacinacaoRegistradaOutput(BaseModel):
    id: str
    n: int
    # Quinto dia do mês seguinte; nulo para vacinação anterior a 01/01/2027 (sem prazo exigido).
    prazo_sda: Optional[str] = None
    avisos: list[str] = []


class VacinacaoAnimalOutput(BaseModel):
    brinco: str
    identificador_oficial: Optional[str] = None
    registro_genealogico: Optional[str] = None


class VacinacaoBruceloseOutput(BaseModel):
    id: str
    property_id: str
    propriedade: str
    data: str
    produto: str
    lote: Optional[str] = None
    validade: Optional[str] = None
    dose: float
    unidade: str
    via: str
    veterinario_nome: str
    veterinario_crmv: Optional[str] = None
    veterinario_uf: Optional[str] = None
    n_animais: int
    # pendente_sda | registrado_sda | excecao. "registrado_sda" só por confirmação humana.
    status_oficial: str
    referencia_atestado: Optional[str] = None
    justificativa_excecao: Optional[str] = None
    prazo_sda: Optional[str] = None
    # no_prazo | vencendo | atrasado | sem_prazo | cumprido | cancelada
    situacao_prazo: str
    cancelada: bool = False
    motivo_cancelamento: Optional[str] = None


class VacinacaoBruceloseDetalheOutput(VacinacaoBruceloseOutput):
    animais: list[VacinacaoAnimalOutput]


class ConfirmarRegistroSdaInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    referencia: str


class ExcecaoSdaInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    justificativa: str


class StatusOficialOutput(BaseModel):
    status_oficial: str


class OkOutput(BaseModel):
    ok: bool = True


class TratoPendenteOutput(BaseModel):
    plano_id: int
    lote_id: str
    lote_nome: str
    produto: str
    quantidade: float
    unidade: str
    frequencia: str
    insumo_id: Optional[int] = None
    confirmado_no_periodo: bool
    ultima_confirmacao: Optional[str] = None


class ConfirmarTratoInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    situacao: Literal["feito", "parcial", "nao_feito"]
    quantidade_aplicada: Annotated[float, _entre("Quantidade aplicada", 0, 1_000_000)]
    baixar_estoque: bool
    notas: Optional[str] = None


class PesagemAceita(BaseModel):
    animal_id: str
    peso: float
    data: str
    alertas: list[str] = Field(default_factory=list)


class PesagemRejeitada(BaseModel):
    linha: int
    conteudo: str
    motivo: str


class ImportarPesagensOutput(BaseModel):
    total_linhas: int
    aceitas: list[PesagemAceita]
    rejeitadas: list[PesagemRejeitada]
    gravadas: int


class AlertaSumidoOutput(BaseModel):
    animal_id: str
    breed: str
    lote_id: Optional[str] = None
    peso_atual: float
    dias_sem_pesagem: int


class AlertaCarenciaOutput(BaseModel):
    animal_id: str
    breed: str
    carencia_ate: str
    dias_restantes: int


class AlertaAbateOutput(BaseModel):
    animal_id: str
    breed: str
    peso_atual: float
    peso_alvo: float
    arrobas: float


class AlertaEstoqueBaixoOutput(BaseModel):
    insumo_id: int
    nome: str
    estoque_atual: float
    estoque_minimo: float
    unidade: str


class AlertaBaixoDesempenhoOutput(BaseModel):
    animal_id: str
    breed: str
    lote_id: Optional[str] = None
    peso_atual: float
    gmd: float
    meta_gmd: float


class AlertasOutput(BaseModel):
    sumidos: list[AlertaSumidoOutput]
    carencia: list[AlertaCarenciaOutput]
    prontos_para_abate: list[AlertaAbateOutput]
    estoque_baixo: list[AlertaEstoqueBaixoOutput]
    baixo_desempenho: list[AlertaBaixoDesempenhoOutput]


class DashboardAlertasOutput(BaseModel):
    sumidos: int
    carencia: int
    prontos_para_abate: int


class RacaContagemOutput(BaseModel):
    raca: str
    quantidade: int


class DashboardResumoOutput(BaseModel):
    total_animais: int
    peso_medio_kg: float
    gmd_medio_kg_dia: Optional[float] = None
    arrobas_produzidas: float
    lotacao_ua_ha: float
    machos: int
    femeas: int
    alertas: DashboardAlertasOutput
    distribuicao_por_raca: list[RacaContagemOutput]


class TransicaoPermitida(BaseModel):
    para: str
    exige_motivo: bool
    exige_autorizacao: bool


class DispositivoOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    codigo_visual: str
    tipo: str
    status: str
    lote: Optional[str] = None
    transicoes_permitidas: list[TransicaoPermitida]


class MudarStatusDispositivoInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    novo_status: str
    motivo: Optional[str] = None


class MudarStatusDispositivoOutput(BaseModel):
    ok: bool
    de: str
    para: str


class RecomendacaoItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    regra: str
    severidade: Literal["alta", "media", "baixa"]
    titulo: str
    motivo: str
    dados: dict[str, Any]
    acao: str


class InsumoInventarioOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    nome: str
    categoria: str
    estoque_atual: float
    estoque_minimo: float
    unidade: str
    custo_unitario: float
    valor_total: float
    status: Literal["critico", "baixo", "ok"]


class PrevisaoEstoqueOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    insumo_id: int
    nome: str
    dias_restantes: Optional[float] = None
    data_ruptura: Optional[str] = None
    comprar_ate: Optional[str] = None
    urgencia: Literal["critica", "atencao", "ok", "sem_dados"]


class RelatorioInventarioItemOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    raca: Optional[str] = None
    sexo: Optional[str] = None
    categoria_idade: str
    idade_display: str
    data_nascimento: Optional[str] = None
    nascimento_estimado: bool
    origem_idade: str
    data_entrada: str
    peso_entrada_kg: float
    peso_atual_kg: float
    ganho_kg: float
    arrobas_atuais: float
    gmd_kg_dia: Optional[float] = None
    status: str
    lote_id: Optional[str] = None
    fornecedor: Optional[str] = None
    nf: Optional[str] = None
    gta: Optional[str] = None
    carencia_ate: Optional[str] = None


class RelatorioPesagemItemOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    animal_id: str
    data: str
    peso_kg: float
    metodo: str
    lote_id: Optional[str] = None
    operador: Optional[str] = None
    observacoes: Optional[str] = None
