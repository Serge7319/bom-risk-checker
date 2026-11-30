"""Declarative component-family attribute profiles for Alternative Finder.

One registry drives supplier normalization keys, datasheet comparison matrices,
engineering scoring, recommendation wording, compact UI, and PDF evidence.
Supplier Direct/Upgrade/Similar labels remain relationship evidence only and
never imply electrical drop-in compatibility.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping


COMPARE_EXACT = "exact"
COMPARE_MOUNTING = "mounting"
COMPARE_NOMINAL = "nominal"
COMPARE_LIMIT_GE = "limit_ge"
COMPARE_LIMIT_LE = "limit_le"
COMPARE_TYPE = "type"


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    compare: str = COMPARE_EXACT
    required: bool = False
    unit: str = ""
    pdf_aliases: tuple[str, ...] = ()
    digikey_params: tuple[str, ...] = ()
    mouser_params: tuple[str, ...] = ()
    value_role: str = "nominal"


@dataclass(frozen=True)
class FamilyProfile:
    id: str
    display_name: str
    markers: tuple[str, ...]
    fields: tuple[FieldSpec, ...]
    omit_common: tuple[str, ...] = ()
    scoring_mode: str = "parametric_matrix"
    requires_pinout_for_dropin: bool = False
    architecture_meaningful: bool = False
    aliases: tuple[str, ...] = ()
    # Semiconductors use package and pin count. Rheostats and other panel
    # parts use their own mechanical interface and must not inherit that gate.
    uses_semiconductor_interface: bool = True


COMMON_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "package", "Package", compare=COMPARE_EXACT, required=True,
        pdf_aliases=("package", "case", "footprint"),
        digikey_params=("Package / Case", "Supplier Device Package"),
        mouser_params=("Package / Case", "Package", "Supplier Device Package"),
        value_role="text",
    ),
    FieldSpec(
        "pin_count", "Pin count", compare=COMPARE_EXACT,
        pdf_aliases=("pin count", "number of pins", "number of balls"),
        digikey_params=("Number of Pins", "Number of Balls", "Ball Count"),
        mouser_params=("Number of Pins", "Pin Count", "Number of Balls"),
    ),
    FieldSpec(
        "mounting_style", "Mounting", compare=COMPARE_MOUNTING, required=True,
        pdf_aliases=("mounting", "mounting type", "mounting style"),
        digikey_params=("Mounting Type",),
        mouser_params=("Mounting Style", "Mounting Type"),
        value_role="text",
    ),
    FieldSpec(
        "voltage_range", "Supply voltage", compare=COMPARE_EXACT, unit="V",
        pdf_aliases=("supply voltage", "operating voltage", "voltage - supply"),
        digikey_params=("Voltage - Supply", "Supply Voltage", "Operating Supply Voltage"),
        mouser_params=("Supply Voltage", "Operating Supply Voltage", "Voltage - Supply"),
        value_role="range",
    ),
    FieldSpec(
        "temperature_range", "Operating temperature", compare=COMPARE_EXACT, unit="C",
        # Do not alias bare "temperature range" — that matches storage lines.
        pdf_aliases=("operating temperature", "operating temp"),
        digikey_params=("Operating Temperature",),
        mouser_params=("Operating Temperature",),
        value_role="range",
    ),
    FieldSpec(
        "storage_temperature", "Storage temperature", compare=COMPARE_EXACT, unit="C",
        pdf_aliases=("storage temperature", "storage temp"),
        digikey_params=("Storage Temperature",),
        mouser_params=("Storage Temperature Range", "Storage Temperature"),
        value_role="range",
    ),
    FieldSpec(
        "lifecycle_status", "Lifecycle", compare=COMPARE_EXACT,
        pdf_aliases=("product status", "lifecycle"), value_role="text",
    ),
)


def _f(
    key: str,
    label: str,
    *,
    compare: str = COMPARE_EXACT,
    required: bool = False,
    unit: str = "",
    pdf: tuple[str, ...] = (),
    digikey: tuple[str, ...] = (),
    mouser: tuple[str, ...] = (),
    role: str = "nominal",
) -> FieldSpec:
    return FieldSpec(
        key=key, label=label, compare=compare, required=required, unit=unit,
        pdf_aliases=pdf or (label.casefold(),),
        digikey_params=digikey, mouser_params=mouser, value_role=role,
    )


FAMILY_PROFILES: dict[str, FamilyProfile] = {}


def _register(profile: FamilyProfile) -> FamilyProfile:
    FAMILY_PROFILES[profile.id] = profile
    for alias in profile.aliases:
        FAMILY_PROFILES[alias] = profile
    return profile


_register(FamilyProfile(
    id="Capacitor", display_name="Capacitor",
    markers=("capacitor", "mlcc", "ceramic cap", "tantalum", "electrolytic", "cap "),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("capacitance", "Capacitance", compare=COMPARE_NOMINAL, required=True, unit="F",
           pdf=("capacitance",), digikey=("Capacitance",), mouser=("Capacitance",)),
        _f("tolerance", "Tolerance", required=True, pdf=("tolerance",),
           digikey=("Tolerance",), mouser=("Tolerance",)),
        _f("rated_voltage", "Rated voltage", compare=COMPARE_LIMIT_GE, required=True, unit="V",
           pdf=("rated voltage", "voltage rating"), role="max",
           digikey=("Voltage - Rated", "Voltage Rating"), mouser=("Voltage Rating", "Voltage - Rated")),
        _f("dielectric", "Dielectric", required=True,
           pdf=("dielectric", "temperature characteristic", "temperature characteristics"),
           digikey=("Temperature Coefficient", "Dielectric"),
           mouser=("Dielectric Characteristic", "Temperature Coefficient")),
        _f("temperature_coefficient", "Temperature characteristic",
           pdf=("temperature characteristic", "temperature characteristics", "temperature coefficient"),
           digikey=("Temperature Coefficient",), mouser=("Temperature Coefficient",)),
        _f("esr", "ESR", compare=COMPARE_LIMIT_LE, unit="Ohm",
           pdf=("esr", "equivalent series resistance"), role="max",
           digikey=("ESR (Equivalent Series Resistance)", "ESR"), mouser=("ESR",)),
        _f("ripple_current", "Ripple current", compare=COMPARE_LIMIT_GE, unit="A",
           pdf=("ripple current",), role="max", digikey=("Ripple Current",), mouser=("Ripple Current",)),
        _f("polarity", "Polarity", compare=COMPARE_TYPE, pdf=("polarity",),
           digikey=("Polarization", "Polarity"), mouser=("Polarity",)),
    ),
))

_register(FamilyProfile(
    id="Potentiometer / rheostat",
    display_name="Potentiometer / rheostat",
    markers=("rheostat", "potentiometer", "wirewound pot", "panel pot"),
    omit_common=("package", "pin_count", "voltage_range"),
    scoring_mode="parametric_matrix",
    architecture_meaningful=False,
    uses_semiconductor_interface=False,
    fields=(
        _f("resistance", "Resistance", compare=COMPARE_NOMINAL, required=True, unit="Ohm",
           pdf=("resistance", "nominal resistance", "resistance value", "ohms value", "ohms"),
           digikey=("Resistance",), mouser=("Resistance",)),
        _f("tolerance", "Tolerance", pdf=("tolerance", "resistance tolerance"),
           digikey=("Tolerance",), mouser=("Tolerance",)),
        _f("power_rating", "Power rating", compare=COMPARE_LIMIT_GE, required=True, unit="W",
           pdf=("power rating", "rated power", "power dissipation", "watts"), role="max",
           digikey=("Power (Watts)", "Power Rating"), mouser=("Power Rating",)),
        # Product pages often label this "Volts" without claiming maximum/RMS.
        # Keep the UI label aligned with that source wording unless an authoritative
        # mapping to "Maximum working voltage" / RMS is cited.
        # UI stays "Volts". Distributor labels like "Maximum Voltage Rating (V)" may
        # be searched, but citation keeps the source field wording and never adds RMS.
        _f("max_working_voltage", "Volts", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("maximum voltage rating", "voltage rating", "volts"), role="max",
           digikey=("Voltage Rating",), mouser=("Voltage Rating",)),
        _f("taper", "Taper", compare=COMPARE_TYPE,
           pdf=("taper", "resistance taper", "linear or logarithmic"),
           digikey=("Taper",), mouser=("Taper",)),
        _f("element_type", "Element type", compare=COMPARE_TYPE,
           pdf=("element", "element type", "resistive element", "construction", "technology"),
           digikey=("Composition", "Resistive Material"), mouser=("Element Type",)),
        _f("turns", "Turns", pdf=("number of turns", "turns"),
           digikey=("Number of Turns",), mouser=("Number of Turns",)),
        _f("rotation_angle", "Rotation",
           pdf=("rotation", "mechanical rotation", "angle of rotation", "mechanical rotation angle")),
        _f("terminal_style", "Terminal style", required=True,
           pdf=("terminal", "terminals", "terminal style", "termination style"),
           digikey=("Termination Style", "Termination"), mouser=("Termination Style",)),
        _f("terminal_count", "Terminal count",
           pdf=("number of terminals", "terminal count")),
        _f("shaft", "Shaft", pdf=("shaft", "shaft diameter", "shaft length"),
           digikey=("Shaft Diameter", "Shaft Length"), mouser=("Shaft Diameter",)),
        _f("bushing", "Bushing", pdf=("bushing", "bushing thread", "mounting bushing")),
        # Diameter stays its own attribute. Never alias bare diameter onto Body.
        _f("diameter", "Diameter", compare=COMPARE_NOMINAL, pdf=("diameter",)),
        _f("body_dimensions", "Body", pdf=("body diameter", "body dimensions", "body size")),
    ),
))

_register(FamilyProfile(
    id="Resistor", display_name="Resistor",
    markers=("resistor", "thick film", "thin film", "chip resistor"),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("resistance", "Resistance", compare=COMPARE_NOMINAL, required=True, unit="Ohm",
           pdf=("resistance",), digikey=("Resistance",), mouser=("Resistance",)),
        _f("tolerance", "Tolerance", required=True, pdf=("tolerance",),
           digikey=("Tolerance",), mouser=("Tolerance",)),
        _f("power_rating", "Power rating", compare=COMPARE_LIMIT_GE, required=True, unit="W",
           pdf=("power rating", "rated power"), role="max",
           digikey=("Power (Watts)", "Power Rating"), mouser=("Power Rating", "Power (Watts)")),
        _f("rated_voltage", "Voltage rating", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("voltage rating",), role="max",
           digikey=("Voltage Rating", "Voltage - Rated"), mouser=("Voltage Rating",)),
        _f("temperature_coefficient", "Temperature coefficient",
           pdf=("temperature coefficient", "tcr"),
           digikey=("Temperature Coefficient",), mouser=("Temperature Coefficient",)),
        _f("pulse_capability", "Pulse / surge capability", pdf=("pulse", "surge"), role="text"),
    ),
))

_register(FamilyProfile(
    id="Inductor", display_name="Inductor",
    markers=("inductor", "ferrite", "choke", "bead"),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("inductance", "Inductance", compare=COMPARE_NOMINAL, required=True, unit="H",
           pdf=("inductance",), digikey=("Inductance",), mouser=("Inductance",)),
        _f("tolerance", "Tolerance", pdf=("tolerance",), digikey=("Tolerance",), mouser=("Tolerance",)),
        _f("saturation_current", "Saturation current", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("saturation current",), role="max",
           digikey=("Current - Saturation",), mouser=("Saturation Current", "Current - Saturation")),
        _f("rated_current", "Rated current", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("rated current", "current rating"), role="max",
           digikey=("Current Rating (Amps)", "Current - Rated", "Current Rating"),
           mouser=("Current Rating", "Rated Current")),
        _f("dcr", "DCR", compare=COMPARE_LIMIT_LE, unit="Ohm", pdf=("dcr", "dc resistance"), role="max",
           digikey=("DC Resistance (DCR)",), mouser=("DC Resistance", "DCR")),
        _f("srf", "SRF", compare=COMPARE_LIMIT_GE, unit="Hz", pdf=("self resonant", "srf"), role="min",
           digikey=("Frequency - Self Resonant", "Self Resonant Frequency"),
           mouser=("Self Resonant Frequency",)),
        _f("shielding", "Shielding", pdf=("shielding",), digikey=("Shielding",), mouser=("Shielding",)),
    ),
))

_register(FamilyProfile(
    id="Diode / protection", display_name="Diode / TVS / LED",
    markers=("tvs", "zener", "schottky", "rectifier", "led ", " light emitting", "diode"),
    omit_common=("voltage_range",), scoring_mode="parametric_matrix",
    fields=(
        _f("device_type", "Diode type / function", compare=COMPARE_TYPE, required=True,
           pdf=("diode type", "type"), digikey=("Diode Type", "Technology"),
           mouser=("Product Type", "Diode Type")),
        _f("polarity", "Polarity", compare=COMPARE_TYPE, pdf=("polarity",),
           digikey=("Polarity",), mouser=("Polarity",)),
        _f("reverse_voltage", "Reverse voltage", compare=COMPARE_LIMIT_GE, required=True, unit="V",
           pdf=("reverse voltage", "vrrm", "breakdown voltage"), role="max",
           digikey=("Voltage - DC Reverse (Vr) (Max)", "Voltage - Reverse Standoff (Typ)",
                    "Voltage - Breakdown (Min)", "Reverse Voltage"),
           mouser=("Reverse Voltage", "Breakdown Voltage", "Working Peak Reverse Voltage")),
        _f("forward_current", "Forward current", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("forward current", "average rectified"), role="max",
           digikey=("Current - Average Rectified (Io)", "Current - Peak Pulse (10/1000µs)", "Forward Current"),
           mouser=("Forward Current", "Average Rectified Current")),
        _f("forward_voltage", "Forward voltage", compare=COMPARE_LIMIT_LE, unit="V",
           pdf=("forward voltage", "vf"), role="max",
           digikey=("Voltage - Forward (Vf) (Max) @ If", "Forward Voltage"), mouser=("Forward Voltage",)),
        _f("recovery_time", "Reverse recovery", compare=COMPARE_LIMIT_LE, unit="s",
           pdf=("reverse recovery", "trr"), role="max",
           digikey=("Reverse Recovery Time (trr)", "Recovery Time"), mouser=("Reverse Recovery Time",)),
        _f("power_rating", "Power", compare=COMPARE_LIMIT_GE, unit="W",
           pdf=("power dissipation", "power rating"), role="max",
           digikey=("Power - Peak Pulse", "Power Dissipation", "Power (Watts)"),
           mouser=("Power Dissipation", "Power Rating")),
        _f("capacitance", "Capacitance", compare=COMPARE_LIMIT_LE, unit="F",
           pdf=("capacitance",), role="max",
           digikey=("Capacitance @ Vr, F", "Capacitance"), mouser=("Capacitance",)),
    ),
))

_register(FamilyProfile(
    id="Bipolar transistor", display_name="Bipolar transistor",
    markers=("bjt", "bipolar transistor", "npn", "pnp", "transistor"),
    omit_common=("voltage_range",), scoring_mode="parametric_matrix",
    requires_pinout_for_dropin=True,
    fields=(
        _f("device_type", "Transistor polarity", compare=COMPARE_TYPE, required=True,
           pdf=("transistor type", "polarity", "npn", "pnp"),
           digikey=("Transistor Type", "Technology"), mouser=("Transistor Polarity", "Transistor Type")),
        _f("collector_emitter_voltage", "VCEO", compare=COMPARE_LIMIT_GE, required=True, unit="V",
           pdf=("vceo", "collector-emitter", "v(br)ceo"), role="max",
           digikey=("Voltage - Collector Emitter Breakdown (Max)", "Vce(max)",
                    "Collector Emitter Voltage VCEO Max"),
           mouser=("Collector-Emitter Voltage VCEO Max", "VCEO")),
        _f("collector_base_voltage", "VCBO", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("vcbo", "collector-base"), role="max",
           digikey=("Voltage - Collector Base (Max)", "VCBO"), mouser=("Collector-Base Voltage VCBO",)),
        _f("collector_current", "IC max", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("collector current", "ic (max)"), role="max",
           digikey=("Current - Collector (Ic) (Max)", "Collector Current"),
           mouser=("Collector Current (Continuous)", "Continuous Collector Current")),
        _f("dc_current_gain", "hFE", compare=COMPARE_EXACT, required=True,
           # Avoid the generic "current gain" alias: it can capture unrelated gain text.
           pdf=("hfe", "dc current gain"), role="min",
           digikey=("DC Current Gain (hFE) (Min) @ Ic, Vce", "DC Current Gain hFE Max"),
           mouser=("DC Current Gain hFE Max", "hFE")),
        _f("power_dissipation", "Power dissipation", compare=COMPARE_LIMIT_GE, required=True, unit="W",
           pdf=("power dissipation", "pd"), role="max",
           digikey=("Power - Max", "Power Dissipation"), mouser=("Power Dissipation", "Pd - Power Dissipation")),
        _f("transition_frequency", "Transition frequency", compare=COMPARE_LIMIT_GE, unit="Hz",
           pdf=("transition frequency", "ft", "f_t"), role="min",
           digikey=("Frequency - Transition", "Transition Frequency"),
           mouser=("Transition Frequency", "Gain Bandwidth Product fT")),
        _f("vce_saturation", "VCE(sat)", compare=COMPARE_LIMIT_LE, unit="V",
           pdf=("vce(sat)", "collector emitter saturation"), role="max",
           digikey=("Vce Saturation (Max) @ Ib, Ic", "Vce Saturation Max"),
           mouser=("Collector-Emitter Saturation Voltage", "Vce(sat)")),
        _f("collector_cutoff_current", "Leakage", compare=COMPARE_LIMIT_LE, unit="A",
           pdf=("collector cutoff", "leakage", "icbo"), role="max",
           digikey=("Current - Collector Cutoff (Max)",), mouser=("Collector Cutoff Current",)),
        _f("pinout", "Pinout / footprint", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration", "pin assignment"), role="text"),
    ),
))

_register(FamilyProfile(
    id="MOSFET", display_name="MOSFET",
    markers=("mosfet", "n-channel", "p-channel", "hexfet", "power fet"),
    omit_common=("voltage_range",), scoring_mode="parametric_matrix",
    requires_pinout_for_dropin=True,
    fields=(
        _f("device_type", "Channel type", compare=COMPARE_TYPE, required=True,
           pdf=("fet type", "channel", "n-channel", "p-channel"),
           digikey=("FET Type", "Transistor Type", "Technology"),
           mouser=("Transistor Polarity", "Channel Type")),
        _f("drain_source_voltage", "VDS", compare=COMPARE_LIMIT_GE, required=True, unit="V",
           pdf=("vds", "drain-source voltage"), role="max",
           digikey=("Drain to Source Voltage (Vdss)", "Vds - Drain-Source Breakdown Voltage"),
           mouser=("Drain-Source Breakdown Voltage", "Vds")),
        _f("continuous_drain_current", "ID", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("drain current", "id (continuous)"), role="max",
           digikey=("Current - Continuous Drain (Id) @ 25°C", "Continuous Drain Current"),
           mouser=("Continuous Drain Current", "Id - Continuous Drain Current")),
        _f("rds_on", "RDS(on)", compare=COMPARE_LIMIT_LE, required=True, unit="Ohm",
           pdf=("rds(on)", "rds on", "drain-source on resistance"), role="max",
           digikey=("Rds On (Max) @ Id, Vgs", "Rds On - Drain-Source Resistance"),
           mouser=("Rds On - Drain-Source Resistance", "Drain-Source Resistance")),
        _f("gate_threshold", "Gate threshold", compare=COMPARE_EXACT, unit="V",
           pdf=("gate threshold", "vgs(th)"),
           digikey=("Vgs(th) (Max) @ Id", "Gate-Source Threshold Voltage"),
           mouser=("Vgs th - Gate-Source Threshold Voltage",)),
        _f("gate_charge", "Gate charge", compare=COMPARE_LIMIT_LE, unit="C",
           pdf=("gate charge", "qg"), role="max",
           digikey=("Gate Charge (Qg) (Max) @ Vgs", "Total Gate Charge"),
           mouser=("Total Gate Charge", "Qg - Gate Charge")),
        _f("power_dissipation", "Power", compare=COMPARE_LIMIT_GE, unit="W",
           pdf=("power dissipation",), role="max",
           digikey=("Power Dissipation (Max)", "Power - Max"), mouser=("Power Dissipation",)),
        _f("thermal_resistance", "Thermal resistance", compare=COMPARE_LIMIT_LE,
           pdf=("thermal resistance", "rθja", "rth"), role="max",
           digikey=("Thermal Resistance",), mouser=("Thermal Resistance",)),
        _f("pinout", "Pinout / footprint", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration"), role="text"),
    ),
))

_register(FamilyProfile(
    id="Regulator", display_name="Regulator / power IC",
    markers=("regulator", "ldo", "buck", "boost", "switching regulator", "voltage regulator"),
    scoring_mode="parametric_matrix", architecture_meaningful=True,
    fields=(
        _f("architecture", "Topology / function", compare=COMPARE_TYPE, required=True,
           pdf=("regulator type", "topology", "function"),
           digikey=("Topology", "Function"), mouser=("Product Type", "Type")),
        _f("voltage_range", "Input voltage range", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("input voltage", "vin"), role="range",
           digikey=("Voltage - Input (Min)", "Voltage - Input (Max)", "Voltage - Input"),
           mouser=("Input Voltage", "Input Voltage MAX")),
        _f("output_voltage", "Output voltage", compare=COMPARE_NOMINAL, required=True, unit="V",
           pdf=("output voltage", "vout"),
           digikey=("Voltage - Output (Min/Fixed)", "Voltage - Output (Max)", "Output Voltage"),
           mouser=("Output Voltage",)),
        _f("rated_current", "Output current", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("output current", "iout"), role="max",
           digikey=("Current - Output", "Output Current"), mouser=("Output Current",)),
        _f("dropout_voltage", "Dropout voltage", compare=COMPARE_LIMIT_LE, unit="V",
           pdf=("dropout",), role="max",
           digikey=("Voltage Dropout (Max)", "Dropout Voltage"), mouser=("Dropout Voltage",)),
        _f("switching_frequency", "Switching frequency", compare=COMPARE_EXACT, unit="Hz",
           pdf=("switching frequency", "fsw"),
           digikey=("Frequency - Switching",), mouser=("Switching Frequency",)),
        _f("pinout", "Enable / feedback / pin compatibility", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration", "enable", "feedback"), role="text"),
        _f("power_dissipation", "Thermal limits", compare=COMPARE_LIMIT_GE, unit="W",
           pdf=("power dissipation", "thermal"), role="max",
           digikey=("Power Dissipation",), mouser=("Power Dissipation",)),
    ),
))

_register(FamilyProfile(
    id="Timer IC", display_name="Timer IC",
    markers=(
        "555 timer",
        "precision timer",
        "timer ic",
        "timing circuit",
        "programmable timer",
        "timers and oscillators",
        "single timer",
        "555 type, timer",
        "555 type",
        "555",
    ),
    scoring_mode="ic_weighted", architecture_meaningful=True,
    fields=(
        _f("architecture", "Function / category", compare=COMPARE_TYPE, required=True,
           pdf=("timer", "function"), digikey=("Type",), mouser=("Product Type",)),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("supply voltage",), role="range",
           digikey=("Voltage - Supply",), mouser=("Supply Voltage",)),
    ),
))

_register(FamilyProfile(
    id="Operational amplifier", display_name="Operational amplifier",
    markers=("operational amplifier", "op amp", "op-amp", "opamp"),
    scoring_mode="ic_weighted", architecture_meaningful=True,
    fields=(
        _f("architecture", "Function / category", compare=COMPARE_TYPE, required=True,
           pdf=("function", "device type"), digikey=(), mouser=()),
        _f("amplifier_type", "Amplifier type", compare=COMPARE_TYPE,
           pdf=("amplifier type",), digikey=("Amplifier Type",), mouser=("Amplifier Type",)),
        _f("channel_count", "Channels", compare=COMPARE_EXACT, required=True,
           pdf=("channels", "number of circuits"),
           digikey=("Number of Circuits",), mouser=("Number of Channels",)),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("supply voltage",), role="range",
           digikey=("Voltage - Supply Span (Min)", "Voltage - Supply Span (Max)", "Voltage - Supply"),
           mouser=("Supply Voltage",)),
        _f("bandwidth_mhz", "Bandwidth", compare=COMPARE_LIMIT_GE, unit="MHz",
           pdf=("bandwidth", "gain bandwidth"), role="min",
           digikey=("Gain Bandwidth Product",), mouser=("Gain Bandwidth Product",)),
        _f("slew_rate_v_us", "Slew rate", compare=COMPARE_LIMIT_GE, pdf=("slew rate",), role="min",
           digikey=("Slew Rate",), mouser=("Slew Rate",)),
        _f("input_offset_mv", "Input offset", compare=COMPARE_LIMIT_LE, unit="mV",
           pdf=("input offset",), role="max",
           digikey=("Voltage - Input Offset",), mouser=("Input Offset Voltage",)),
        _f("input_bias_na", "Input bias", compare=COMPARE_LIMIT_LE, unit="nA",
           pdf=("input bias",), role="max",
           digikey=("Current - Input Bias",), mouser=("Input Bias Current",)),
        _f("pinout", "Pinout", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration"), role="text"),
    ),
))

_register(FamilyProfile(
    id="Logic / interface IC", display_name="Analog / logic / interface IC",
    markers=("comparator", "shift register", "inverter", "logic gate", "buffer",
             "transceiver", "interface", "level shifter", "uart", "i2c", "spi ",
             "analog switch", "multiplexer", "mux "),
    scoring_mode="ic_weighted", architecture_meaningful=True,
    fields=(
        _f("architecture", "Function / category", compare=COMPARE_TYPE, required=True,
           pdf=("logic type", "function", "category"),
           digikey=("Logic Type", "Function"), mouser=("Product Type", "Logic Type")),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("supply voltage",), role="range",
           digikey=("Voltage - Supply",), mouser=("Supply Voltage",)),
        _f("interface", "I/O / interface type", compare=COMPARE_TYPE,
           pdf=("interface", "protocol", "i/o"),
           digikey=("Interface", "Protocol"), mouser=("Interface Type",)),
        _f("frequency_mhz", "Key performance limit", compare=COMPARE_LIMIT_GE, unit="Hz",
           pdf=("frequency", "data rate", "propagation"), role="min",
           digikey=("Data Rate", "Frequency", "Max Propagation Delay"), mouser=("Data Rate", "Frequency")),
        _f("pinout", "Pinout", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration"), role="text"),
    ),
))

_register(FamilyProfile(
    id="EEPROM memory", display_name="EEPROM memory",
    markers=("eeprom", "electrically erasable prom", "serial eeprom",
             "24aa", "24lc", "24fc", "24xx", "at24", "m95", "93c"),
    omit_common=("voltage_range",),
    scoring_mode="resource_device", requires_pinout_for_dropin=True,
    architecture_meaningful=True,
    fields=(
        _f("memory_technology", "Memory technology", compare=COMPARE_TYPE, required=True,
           pdf=("serial eeprom", "electrically erasable prom", "eeprom"),
           digikey=("Memory Type",), mouser=("Memory Type",), role="text"),
        _f("memory_organization", "Capacity / organization", compare=COMPARE_EXACT, required=True,
           pdf=("memory organization", "memory size", "density"),
           digikey=("Memory Size", "Memory Organization"),
           mouser=("Memory Size", "Memory Organization"), role="text"),
        _f("interface_type", "Interface / bus type", compare=COMPARE_TYPE, required=True,
           pdf=("two-wire serial interface", "serial interface", "i2c compatible", "spi interface"),
           digikey=("Interface", "Memory Interface"),
           mouser=("Interface", "Interface Type"), role="text"),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("vcc range", "supply voltage", "operating voltage"), role="range",
           digikey=("Voltage - Supply", "Supply Voltage"),
           mouser=("Supply Voltage", "Operating Supply Voltage")),
        _f("max_clock_frequency", "Maximum clock frequency", compare=COMPARE_LIMIT_GE,
           required=True, unit="Hz",
           pdf=("maximum clock frequency", "max clock frequency", "clock frequency"),
           digikey=("Clock Frequency", "Maximum Clock Frequency"),
           mouser=("Maximum Clock Frequency", "Clock Frequency"), role="max"),
        _f("page_write_time", "Page write time", compare=COMPARE_LIMIT_LE, unit="s",
           pdf=("page write time",), digikey=("Page Write Time", "Write Cycle Time"),
           mouser=("Page Write Time", "Write Cycle Time"), role="max"),
        _f("data_retention", "Data retention", compare=COMPARE_LIMIT_GE, unit="years",
           pdf=("data retention",), digikey=("Data Retention",), mouser=("Data Retention",),
           role="min"),
        _f("write_protection", "Write protection", compare=COMPARE_TYPE,
           pdf=("hardware write-protect", "write protect", "write protection"),
           digikey=("Write Protection",), mouser=("Write Protection",), role="text"),
    ),
))

_register(FamilyProfile(
    id="Flash memory", display_name="Flash memory",
    markers=(
        "flash memory", "nor flash", "nand flash", "flash rom",
        "am29f", "am29l", "s29gl", "s29al", "m29f", "sst39sf",
        "sst39wf", "sst39lf", "at49f", "mx29f", "w29", "ft29f",
    ),
    scoring_mode="resource_device", requires_pinout_for_dropin=True,
    architecture_meaningful=True,
    fields=(
        _f("memory_type", "Memory technology", compare=COMPARE_TYPE, required=True,
           pdf=("nor flash", "nand flash", "flash memory", "flash rom"), role="text"),
        _f("memory_organization", "Capacity / organization", compare=COMPARE_EXACT, required=True,
           pdf=("memory organization", "1 megabit", "1 mbit", "128 k x 8", "1 m x 8"), role="text",
           digikey=("Memory Size", "Memory Organization"),
           mouser=("Memory Size", "Memory Organization")),
        _f("data_bus_width", "Data bus width", compare=COMPARE_EXACT, required=True,
           pdf=("data bus width", "data inputs/outputs", "dq0–dq7", "dq0-dq7"), role="text"),
        _f("address_width", "Address width", compare=COMPARE_EXACT,
           pdf=("address width", "address inputs", "a0–a16", "a0-a16"), role="text"),
        _f("interface_type", "Interface / bus type", compare=COMPARE_TYPE, required=True,
           pdf=("parallel interface", "interface type", "parallel flash", "serial flash"),
           digikey=("Interface", "Interface Type"), mouser=("Interface Type",), role="text"),
        _f("read_access_time", "Read access time", compare=COMPARE_EXACT, required=True, unit="s",
           pdf=("max access time", "address to output delay", "ce access"),
           digikey=("Access Time", "Address Access Time"),
           mouser=("Access Time",)),
        _f("read_cycle_time", "Read cycle time", compare=COMPARE_EXACT, unit="s",
           pdf=("read cycle time",), digikey=("Read Cycle Time",), mouser=("Read Cycle Time",)),
        _f("chip_enable_access_time", "Chip-enable access time", compare=COMPARE_EXACT, unit="s",
           pdf=("ce access", "chip enable access"), digikey=("Chip Enable Access Time",),
           mouser=("Chip Enable Access Time",)),
        _f("output_enable_access_time", "Output-enable access time", compare=COMPARE_EXACT, unit="s",
           pdf=("oe access", "output enable access"), digikey=("Output Enable Access Time",),
           mouser=("Output Enable Access Time",)),
        _f("program_time", "Byte-program time", compare=COMPARE_EXACT, unit="s",
           pdf=("byte program time", "program time"), digikey=("Write Cycle Time",),
           mouser=("Write Cycle Time",)),
        _f("sector_geometry", "Sector geometry", compare=COMPARE_EXACT,
           pdf=("sector geometry", "sector size", "sector addresses table", "sectors are"), role="text"),
        _f("erase_behavior", "Erase behavior", compare=COMPARE_TYPE,
           pdf=("erase suspend/resume", "erase suspend", "sector erase capability"), role="text"),
        _f("write_protection", "Write / sector protection", compare=COMPARE_TYPE,
           pdf=("sector protection", "hardware data protection", "software data protection"), role="text"),
        _f("erase_endurance", "Program / erase endurance", compare=COMPARE_EXACT,
           pdf=("program/erase endurance", "program/erase cycles", "erase cycles per sector"), role="text"),
        _f("data_retention", "Data retention", compare=COMPARE_EXACT,
           pdf=("minimum pattern data retention time", "data retention"), role="text"),
        _f("pinout", "Pinout / configuration", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration"), role="text"),
    ),
))

_register(FamilyProfile(
    id="MCU / processor", display_name="MCU / processor",
    markers=("microcontroller", "mcu", "microprocessor", "processor", "arm cortex", "stm32", "avr "),
    scoring_mode="resource_device", requires_pinout_for_dropin=True, architecture_meaningful=True,
    aliases=("Logic / processor",),
    fields=(
        _f("architecture", "Device family / architecture", compare=COMPARE_TYPE, required=True,
           pdf=("core", "architecture", "family"),
           digikey=("Core Processor", "Series"), mouser=("Core", "Product Type")),
        _f("memory_size", "Memory resources", compare=COMPARE_LIMIT_GE,
           pdf=("flash", "ram", "memory"), role="min",
           digikey=("Program Memory Size", "RAM Size"), mouser=("Program Memory Size", "RAM Size")),
        _f("io_count", "I/O count", compare=COMPARE_LIMIT_GE,
           pdf=("number of i/o", "i/o"), role="min",
           digikey=("Number of I/O",), mouser=("Number of I/Os",)),
        _f("voltage_range", "Voltage domains", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("voltage - supply", "core voltage"), role="range",
           digikey=("Voltage - Supply (Vcc/Vdd)",), mouser=("Supply Voltage",)),
        _f("frequency_mhz", "Clock / speed", compare=COMPARE_LIMIT_GE, unit="Hz",
           pdf=("speed", "clock", "frequency"), role="min",
           digikey=("Speed", "Maximum Clock Frequency"), mouser=("Maximum Clock Frequency",)),
        _f("peripherals", "Peripheral capabilities", compare=COMPARE_EXACT,
           pdf=("peripherals", "connectivity"),
           digikey=("Peripherals", "Connectivity"), mouser=("Peripherals",)),
        _f("pinout", "Pinout / configuration compatibility", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration"), role="text"),
    ),
))

_register(FamilyProfile(
    id="FPGA / CPLD", display_name="Programmable logic (FPGA / CPLD / PAL / GAL / PLD)",
    markers=("fpga", "cpld", "pal ", "gal ", "pld", "programmable array logic", "artix", "kintex", "virtex", "cyclone", "max ii"),
    scoring_mode="resource_device", requires_pinout_for_dropin=True, architecture_meaningful=True,
    fields=(
        _f("architecture", "Device family", compare=COMPARE_TYPE, required=True,
           pdf=("device family", "product family", "device series", "product series"),
           digikey=("Series", "Family"), mouser=("Product Type", "Series")),
        _f("logic_resources", "Logic resources", compare=COMPARE_LIMIT_GE, required=True,
           pdf=("logic elements", "lut", "macrocells", "system gates"), role="min",
           digikey=("Number of Logic Elements/Cells", "Number of LABs/CLBs", "Number of Macrocells"),
           mouser=("Number of Logic Elements", "Number of Macrocells")),
        _f("max_propagation_delay", "Maximum propagation delay (tPD)", compare=COMPARE_LIMIT_LE,
           unit="s", pdf=("maximum pin-to-pin delay", "max pin-to-pin delay",
                           "maximum propagation delay", "max propagation delay",
                           "propagation delay", "t PD", "tPD"), role="max"),
        _f("memory_size", "Memory resources", compare=COMPARE_LIMIT_GE,
           pdf=("total ram", "block ram"), role="min",
           digikey=("Total RAM Bits",), mouser=("Embedded Memory",)),
        _f("io_count", "I/O count", compare=COMPARE_LIMIT_GE, required=True,
           pdf=("number of i/o",), role="min", digikey=("Number of I/O",), mouser=("Number of I/Os",)),
        _f("voltage_range", "Voltage domains", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("voltage - supply", "vcc power supply"), role="range",
           digikey=("Voltage - Supply",), mouser=("Supply Voltage",)),
        _f("pinout", "Pinout / configuration compatibility", compare=COMPARE_EXACT, required=True,
           pdf=("pinout", "pin configuration", "pin assignment"), role="text"),
    ),
))

_register(FamilyProfile(
    id="ASIC / custom IC",
    display_name="ASIC / custom IC",
    markers=(
        "application-specific integrated circuit",
        "application specific integrated circuit",
        "custom silicon",
        "custom integrated circuit",
        "asic",
    ),
    scoring_mode="resource_device",
    requires_pinout_for_dropin=True,
    architecture_meaningful=False,
    aliases=("ASIC", "application-specific IC"),
    fields=(
        _f(
            "architecture",
            "Function / implementation",
            compare=COMPARE_TYPE,
            required=True,
            # ASIC datasheets contain broad application and architecture prose.
            # Use explicit functional labels so unrelated body text cannot be
            # promoted into a material difference.
            pdf=("asic function", "device function", "asic type", "device type"),
            role="text",
        ),
        _f(
            "io_count",
            "I/O count",
            compare=COMPARE_LIMIT_GE,
            required=True,
            pdf=("number of i/o", "i/o count", "input/output count"),
            role="min",
        ),
        _f(
            "voltage_range",
            "Voltage domains",
            compare=COMPARE_EXACT,
            required=True,
            unit="V",
            pdf=("operating supply voltage", "supply voltage", "core voltage"),
            role="range",
        ),
        _f(
            "pinout",
            "Pinout / configuration compatibility",
            compare=COMPARE_EXACT,
            required=True,
            pdf=("pinout", "pin configuration", "pin assignment"),
            role="text",
        ),
    ),
))

_register(FamilyProfile(
    id="Connector / electromechanical", display_name="Connector",
    markers=("connector", "header", "receptacle", "plug ", "socket"),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("positions", "Positions", compare=COMPARE_EXACT, required=True,
           pdf=("positions", "number of positions", "number of contacts"),
           digikey=("Number of Positions",), mouser=("Number of Positions",)),
        _f("pitch", "Pitch", compare=COMPARE_NOMINAL, required=True, unit="m",
           pdf=("pitch",), digikey=("Pitch - Mating", "Pitch"), mouser=("Pitch",)),
        _f("rated_current", "Current rating", compare=COMPARE_LIMIT_GE, unit="A",
           pdf=("current rating",), role="max",
           digikey=("Current Rating (Amps)",), mouser=("Current Rating",)),
        _f("rated_voltage", "Voltage rating", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("voltage rating",), role="max",
           digikey=("Voltage Rating",), mouser=("Voltage Rating",)),
        _f("mating_style", "Mating / interface", compare=COMPARE_TYPE, required=True,
           pdf=("connector type", "gender", "mating"),
           digikey=("Connector Type", "Gender"), mouser=("Product Type", "Gender")),
    ),
))

_register(FamilyProfile(
    id="Relay", display_name="Relay", markers=("relay",),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("device_type", "Relay type / contact form", compare=COMPARE_TYPE, required=True,
           pdf=("contact form", "relay type"),
           digikey=("Contact Form", "Relay Type"), mouser=("Contact Form", "Relay Type")),
        _f("coil_voltage", "Coil voltage", compare=COMPARE_NOMINAL, required=True, unit="V",
           pdf=("coil voltage",), digikey=("Coil Voltage",), mouser=("Coil Voltage",)),
        _f("rated_current", "Contact current", compare=COMPARE_LIMIT_GE, required=True, unit="A",
           pdf=("contact rating", "switching current"), role="max",
           digikey=("Contact Rating (Current)",), mouser=("Contact Current Rating",)),
        _f("rated_voltage", "Contact voltage", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("contact voltage",), role="max",
           digikey=("Switching Voltage",), mouser=("Contact Voltage",)),
    ),
))

_register(FamilyProfile(
    id="Switch", display_name="Switch",
    markers=("switch", "tactile", "pushbutton", "dip switch"),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("device_type", "Switch type", compare=COMPARE_TYPE, required=True,
           pdf=("switch type", "circuit"),
           digikey=("Circuit", "Switch Type"), mouser=("Switch Type", "Circuit")),
        _f("rated_current", "Current rating", compare=COMPARE_LIMIT_GE, unit="A",
           pdf=("current rating",), role="max",
           digikey=("Current Rating (Amps)",), mouser=("Current Rating",)),
        _f("rated_voltage", "Voltage rating", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("voltage rating",), role="max",
           digikey=("Voltage Rating - AC", "Voltage Rating - DC"), mouser=("Voltage Rating",)),
    ),
))

_register(FamilyProfile(
    id="Oscillator / crystal", display_name="Crystal / oscillator",
    markers=(
        "crystal oscillator",
        "mems oscillator",
        "clock oscillator",
        "crystal",
        "xtal",
        "vcxo",
        "ocxo",
        "tcxo",
        "oscillator",
    ),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("frequency_mhz", "Frequency", compare=COMPARE_NOMINAL, required=True, unit="Hz",
           pdf=("frequency",), digikey=("Frequency",), mouser=("Frequency",)),
        _f("frequency_tolerance", "Frequency tolerance", required=True,
           pdf=("frequency tolerance", "stability"),
           digikey=("Frequency Stability", "Frequency Tolerance"), mouser=("Frequency Stability",)),
        _f("load_capacitance", "Load capacitance", compare=COMPARE_NOMINAL, unit="F",
           pdf=("load capacitance",), digikey=("Load Capacitance",), mouser=("Load Capacitance",)),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, unit="V",
           pdf=("voltage - supply",), role="range",
           digikey=("Voltage - Supply",), mouser=("Supply Voltage",)),
    ),
))

_register(FamilyProfile(
    id="Sensor", display_name="Sensor",
    markers=("sensor", "accelerometer", "gyroscope", "magnetometer", "temperature sensor", "humidity"),
    omit_common=("pin_count",), scoring_mode="parametric_matrix",
    fields=(
        _f("device_type", "Sensor type", compare=COMPARE_TYPE, required=True,
           pdf=("sensor type",), digikey=("Sensor Type",), mouser=("Product Type",)),
        _f("measurement_range", "Measurement range", compare=COMPARE_EXACT, required=True,
           pdf=("measurement range", "range"),
           digikey=("Measuring Range", "Acceleration Range"), mouser=("Measuring Range",)),
        _f("accuracy", "Accuracy", compare=COMPARE_EXACT, pdf=("accuracy", "sensitivity"),
           digikey=("Accuracy", "Sensitivity"), mouser=("Accuracy",)),
        _f("interface", "Interface", compare=COMPARE_TYPE, required=True,
           pdf=("interface", "output type"),
           digikey=("Output Type", "Interface"), mouser=("Interface", "Output Type")),
        _f("voltage_range", "Supply voltage", compare=COMPARE_EXACT, required=True, unit="V",
           pdf=("supply voltage",), role="range",
           digikey=("Voltage - Supply",), mouser=("Supply Voltage",)),
    ),
))

_register(FamilyProfile(
    id="Transformer", display_name="Transformer", markers=("transform",),
    omit_common=("pin_count", "voltage_range"), scoring_mode="parametric_matrix",
    fields=(
        _f("turns_ratio", "Turns ratio", compare=COMPARE_EXACT, required=True,
           pdf=("turns ratio",), digikey=("Turns Ratio - Primary:Secondary",), mouser=("Turns Ratio",)),
        _f("isolation_voltage", "Isolation voltage", compare=COMPARE_LIMIT_GE, unit="V",
           pdf=("isolation voltage",), role="max",
           digikey=("Voltage - Isolation",), mouser=("Isolation Voltage",)),
        _f("power_rating", "Power rating", compare=COMPARE_LIMIT_GE, unit="W",
           pdf=("power rating",), role="max", digikey=("Power Rating",), mouser=("Power Rating",)),
        _f("inductance", "Inductance", compare=COMPARE_NOMINAL, unit="H",
           pdf=("inductance",), digikey=("Inductance",), mouser=("Inductance",)),
    ),
))

_register(FamilyProfile(
    id="General electronic component", display_name="General",
    markers=(), fields=(), scoring_mode="parametric_matrix",
))

_INFERENCE_ORDER: tuple[str, ...] = (
    "EEPROM memory", "Flash memory", "FPGA / CPLD", "ASIC / custom IC", "MCU / processor", "Operational amplifier", "Timer IC",
    "Logic / interface IC",
    "Regulator", "MOSFET", "Bipolar transistor", "Diode / protection", "Capacitor",
    "Potentiometer / rheostat", "Resistor", "Inductor", "Transformer",
    "Oscillator / crystal", "Sensor", "Relay", "Switch", "Connector / electromechanical",
)

_PROGRAMMABLE_LOGIC_MPN_RE = re.compile(
    r"\b(?:"
    r"PAL(?:CE)?(?:16[LVR]8|20[LVR]8|22V10)[A-Z0-9]*|"
    r"GAL(?:16V8|20V8|22V10)[A-Z0-9]*|"
    r"ATF(?:16V8|22V10|150[248]|750)[A-Z0-9]*"
    r")\b",
    re.IGNORECASE,
)

_SIEMENS_ERTEC_200P_ASIC_MPN_RE = re.compile(
    r"\b6ES7195-0BH[0-3][0-3]-0XA0\b",
    re.IGNORECASE,
)


def get_family_profile(family: str | None) -> FamilyProfile:
    name = str(family or "").strip()
    if name in FAMILY_PROFILES:
        return FAMILY_PROFILES[name]
    if name == "Transistor / MOSFET":
        return FAMILY_PROFILES["Bipolar transistor"]
    if name == "Logic / processor":
        return FAMILY_PROFILES["MCU / processor"]
    return FAMILY_PROFILES["General electronic component"]


def infer_family_id(part: Mapping) -> str:
    text = " ".join(
        str(part.get(key) or "")
        for key in (
            "description", "Description", "architecture", "manufacturer_part_number",
            "mpn", "MPN", "device_type", "Category", "category", "primary_category",
            "Primary Category", "product_type", "Product Type", "Function", "function",
            "Type", "type",
        )
    ).casefold()
    # DigiKey/Mouser clock-timing categories often say "Timers and Oscillators".
    # Prefer Timer IC when timer language is present so crystals are not inferred.
    timer_combo = (
        "timers and oscillators" in text
        or "programmable timer" in text
        or "single timer" in text
        or "555 type" in text
        or "timer ic" in text
        or "precision timer" in text
    )
    if timer_combo and "crystal" not in text and "xtal" not in text:
        return "Timer IC"
    # Legacy PAL/GAL and Atmel/Microchip ATF order codes are often listed by
    # distributors only as a bare IC number, without a "PLD" category. Their
    # structured part-number families are strong identification evidence.
    mpn_text = " ".join(
        str(part.get(key) or "") for key in ("manufacturer_part_number", "mpn", "MPN")
    )
    if _PROGRAMMABLE_LOGIC_MPN_RE.search(mpn_text):
        return "FPGA / CPLD"
    # Siemens ERTEC 200P ASIC order codes are specific enough to identify the
    # device family even when a distributor has no record. This only selects
    # the family profile; it does not verify the manufacturer or any values.
    if _SIEMENS_ERTEC_200P_ASIC_MPN_RE.search(mpn_text):
        return "ASIC / custom IC"
    for family_id in _INFERENCE_ORDER:
        profile = FAMILY_PROFILES[family_id]
        for marker in profile.markers:
            if not marker:
                continue
            if family_id == "ASIC / custom IC" and marker == "asic":
                marker_matches = bool(re.search(r"(?<![a-z0-9])asic(?![a-z0-9])", text))
            elif family_id == "FPGA / CPLD" and marker in {"pal ", "gal ", "pld"}:
                marker_matches = bool(
                    re.search(r"(?<![a-z0-9])(?:pal|gal|pld)(?=$|[\s\-_0-9])", text)
                )
            else:
                marker_matches = marker in text
            if not marker_matches:
                continue
            if family_id == "Oscillator / crystal" and (
                "timer" in text or re.search(r"(?<![a-z0-9])555(?![a-z0-9])", text)
            ):
                # Keep crystals when explicitly named; otherwise timer language wins.
                if "crystal" not in text and "xtal" not in text and marker == "oscillator":
                    continue
            return family_id
    return "General electronic component"


def comparison_fields(profile: FamilyProfile) -> list[FieldSpec]:
    fields: list[FieldSpec] = []
    for spec in COMMON_FIELD_SPECS:
        if spec.key in profile.omit_common:
            continue
        fields.append(spec)
    seen = {spec.key for spec in fields}
    for spec in profile.fields:
        if spec.key in seen:
            fields = [item for item in fields if item.key != spec.key]
            seen.discard(spec.key)
        fields.append(spec)
        seen.add(spec.key)
    return fields


def all_parametric_keys(include_common: bool = True) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    unique_profiles = {id(p): p for p in FAMILY_PROFILES.values()}.values()
    sources: list[FieldSpec] = list(COMMON_FIELD_SPECS) if include_common else []
    for profile in unique_profiles:
        sources.extend(profile.fields)
    for spec in sources:
        if spec.key not in seen:
            seen.add(spec.key)
            keys.append(spec.key)
    return tuple(keys)


def digikey_parametric_map() -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for profile in {id(p): p for p in FAMILY_PROFILES.values()}.values():
        for spec in (*COMMON_FIELD_SPECS, *profile.fields):
            if not spec.digikey_params:
                continue
            existing = mapping.setdefault(spec.key, [])
            for name in spec.digikey_params:
                if name not in existing:
                    existing.append(name)
    return mapping


def mouser_parametric_map() -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for profile in {id(p): p for p in FAMILY_PROFILES.values()}.values():
        for spec in (*COMMON_FIELD_SPECS, *profile.fields):
            if not spec.mouser_params:
                continue
            existing = mapping.setdefault(spec.key, [])
            for name in spec.mouser_params:
                if name not in existing:
                    existing.append(name)
    return mapping


def pdf_label_aliases() -> dict[str, tuple[str, ...]]:
    aliases: dict[str, tuple[str, ...]] = {}
    for profile in {id(p): p for p in FAMILY_PROFILES.values()}.values():
        for spec in (*COMMON_FIELD_SPECS, *profile.fields):
            aliases[spec.label] = spec.pdf_aliases or (spec.label.casefold(),)
    return aliases


def legacy_family_fields() -> dict[str, tuple[tuple[str, str], ...]]:
    result: dict[str, tuple[tuple[str, str], ...]] = {}
    for family_id in _INFERENCE_ORDER:
        profile = FAMILY_PROFILES[family_id]
        result[profile.id] = tuple((spec.label, spec.key) for spec in profile.fields)
    result["Transistor / MOSFET"] = result["Bipolar transistor"]
    result["Logic / processor"] = result["MCU / processor"]
    return result


PASSIVE_FAMILY_IDS = frozenset({"Capacitor", "Resistor", "Inductor"})
DISCRETE_PARAMETRIC_FAMILY_IDS = frozenset({
    "Capacitor", "Resistor", "Inductor", "Transformer", "Diode / protection",
    "Bipolar transistor", "MOSFET", "Relay", "Switch",
    "Connector / electromechanical", "Oscillator / crystal", "Sensor", "Regulator",
})
