from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

import formas

TITULO_MAX = 80


def _limpiar_titulo(valor):
    """Nombre del trabajo: sin espacios de más y cortado a TITULO_MAX.
    Vacío queda en "" (al editar, borra el nombre; al crear, se guarda vacío)."""
    if valor is None:
        return None
    return " ".join(str(valor).split())[:TITULO_MAX]


class ContornoForma(BaseModel):
    puntos: list[tuple[float, float]] = Field(min_length=3, max_length=20000)
    hueco: bool = False


class FormaPieza(BaseModel):
    """Contorno real de una pieza que no es un rectángulo (ver formas.py).
    Los metros y la superficie se recalculan siempre desde los puntos: no
    se confía en lo que manda el navegador."""

    origen: str = "dxf"
    archivo: Optional[str] = None
    contornos: list[ContornoForma] = Field(min_length=1, max_length=500)
    metros_exterior: float = 0
    metros_calados: float = 0
    calados: int = 0
    area_m2: float = 0

    @model_validator(mode="after")
    def recalcular(self):
        m = formas.metricas([c.model_dump() for c in self.contornos])
        for campo, valor in m.items():
            setattr(self, campo, valor)
        return self


class TipoCorte(str, Enum):
    vertical = "vertical"
    router = "router"
    laser = "laser"


class FilaCorte(BaseModel):
    descripcion: str = ""
    cantidad: int = 1
    alto: int = 2750
    ancho: int = 1830
    canto_1: bool = False
    canto_2: bool = False
    canto_3: bool = False
    canto_4: bool = False
    rotar: bool = True
    # Material propio de esta pieza (ej. el fondo de 5.5 mm de un mueble de
    # melamina de 18 mm). Los tres en None = usa el material principal de
    # la solicitud.
    material: Optional[str] = None
    material_id: Optional[int] = None
    material_manual_id: Optional[int] = None
    # Contorno real si la pieza no es rectangular (importada de un DXF).
    # alto/ancho son entonces el rectángulo que ocupa en la placa.
    forma: Optional[FormaPieza] = None

    @model_validator(mode="after")
    def sin_cantos_si_tiene_forma(self):
        # L1/L2/A1/A2 son lados de un rectángulo: en una pieza con forma no
        # tienen sentido (el canto de piezas con forma queda para más adelante).
        if self.forma is not None:
            self.canto_1 = self.canto_2 = self.canto_3 = self.canto_4 = False
        return self


class SolicitudCorteIn(BaseModel):
    contacto: str
    telefono: str
    # Nombre del trabajo, opcional ("Placard del dormitorio").
    titulo: Optional[str] = None
    _titulo = field_validator("titulo")(_limpiar_titulo)
    email: Optional[str] = None
    fecha: Optional[str] = None
    con_material: bool = True
    material: Optional[str] = "MDF"
    material_id: Optional[int] = None
    material_manual_id: Optional[int] = None
    tipo_corte: TipoCorte = TipoCorte.vertical
    cortes: list[FilaCorte] = Field(default_factory=list)

    @field_validator("contacto", "telefono")
    @classmethod
    def no_vacio(cls, v):
        if not v or not v.strip():
            raise ValueError("campo requerido")
        return v.strip()


class SolicitudCorteUpdate(BaseModel):
    contacto: Optional[str] = None
    titulo: Optional[str] = None
    _titulo = field_validator("titulo")(_limpiar_titulo)
    telefono: Optional[str] = None
    email: Optional[str] = None
    fecha: Optional[str] = None
    con_material: Optional[bool] = None
    material: Optional[str] = None
    material_id: Optional[int] = None
    material_manual_id: Optional[int] = None
    espesor_canto_mm: Optional[float] = None
    tipo_corte: Optional[TipoCorte] = None
    cortes: Optional[list[FilaCorte]] = None


class CalculoCortesIn(BaseModel):
    """Lo necesario para calcular el diagrama sin guardar la solicitud (Nueva
    solicitud y la vista previa del detalle). `espesor_canto_mm` vacío = el de
    Configuración, igual que en el plano guardado."""

    con_material: bool = True
    material: Optional[str] = None
    material_id: Optional[int] = None
    material_manual_id: Optional[int] = None
    tipo_corte: TipoCorte
    espesor_canto_mm: Optional[float] = Field(default=None, ge=0)
    cortes: list[FilaCorte]


class CancelarIn(BaseModel):
    motivo: Optional[str] = None


class Etapa(str, Enum):
    por_hacer = "por_hacer"
    en_proceso = "en_proceso"
    terminado = "terminado"


class EtapaIn(BaseModel):
    etapa: Etapa


class MedidaMaterialIn(BaseModel):
    odoo_id: int
    nombre: str
    ancho: Optional[int] = None
    largo: Optional[int] = None
    habilitado: bool = True
    precio_manual: Optional[float] = None
    tiene_veta: bool = False


class DistribucionIn(BaseModel):
    tipo_corte: TipoCorte = TipoCorte.vertical
    cortes: list[FilaCorte]
    ancho_placa: int
    largo_placa: int
    material_id: Optional[int] = None
    material_manual_id: Optional[int] = None


class MaterialManualIn(BaseModel):
    id: Optional[int] = None
    categoria: str = "material"
    nombre: str
    precio: float
    ancho: Optional[int] = None
    largo: Optional[int] = None
    habilitado: bool = True
    tiene_veta: bool = False

    @field_validator("categoria")
    @classmethod
    def categoria_valida(cls, v):
        if v not in ("material", "servicio"):
            raise ValueError("categoria debe ser 'material' o 'servicio'")
        return v


class EmpresaIn(BaseModel):
    nombre: Optional[str] = None
    telefono: Optional[str] = None
    direccion: Optional[str] = None

    @field_validator("nombre", "telefono", "direccion")
    @classmethod
    def limpiar(cls, v):
        v = (v or "").strip()
        return v or None


class ConfiguracionMaquinaIn(BaseModel):
    vertical_kerf_mm: float = Field(default=4, ge=0.01, allow_inf_nan=False)
    vertical_margen_mm: float = Field(default=10, ge=0, allow_inf_nan=False)
    router_avance_mm_min: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    router_pasadas: int | None = Field(default=None, gt=0, le=2147483647, strict=True)
    kerf_mm: float
    margen_mm: float = 0
    laser_kerf_mm: float = Field(default=0.2, ge=0)
    laser_margen_mm: float = Field(default=0.2, ge=0)
    modo_canto: str = "agregar"
    espesor_canto_default_mm: float = 0.45
    canto_umbral_mm: float = 0

    @field_validator("modo_canto")
    @classmethod
    def modo_canto_valido(cls, v):
        if v not in ("ninguno", "descontar", "agregar"):
            raise ValueError("modo_canto debe ser 'ninguno', 'descontar' o 'agregar'")
        return v
