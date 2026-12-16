"""
Starter property catalog: units, property definitions and groups.

Loaded by seed_hdb, and usable on its own from a shell on any database
(`from hdb.catalog_seed import seed_catalog; seed_catalog()`): it only ever
*adds* what is missing and never edits an existing entry, so it is safe to
re-run and cannot upset definitions an admin has already changed or that are
in use. Real deployments are expected to review and extend this list in the
Django admin (Units, Property definitions, Property groups).

One unit per dimension is deliberate: values of different properties of the
same dimension are only comparable if they use the same unit. The admin warns
when a new definition breaks that convention.
"""

from .models import PropertyDef, PropertyGroup, Unit

# (symbol, dimension, description)
UNITS = [
    ("mm",  "length",      "millimetre"),
    ("kg",  "mass",        "kilogram"),
    ("W",   "power",       "watt"),
    ("V",   "voltage",     "volt"),
    ("nA",  "current",     "nanoampere"),
    ("ps",  "time",        "picosecond"),
    ("°C",  "temperature", "degree Celsius"),
]

# name, category, value_type, unit, extra fields, description
_NUM, _CHOICE, _BOOL, _DATE, _FILE = "number", "choice", "boolean", "date", "file"
DEFINITIONS = [
    # physical
    ("Weight",                "physical", _NUM, "kg", {"min_value": 0}, "Mass of one item."),
    ("Length",                "physical", _NUM, "mm", {"min_value": 0}, "Longest outer dimension."),
    ("Width",                 "physical", _NUM, "mm", {"min_value": 0}, "Outer dimension across."),
    ("Height",                "physical", _NUM, "mm", {"min_value": 0}, "Outer dimension, vertical."),
    ("Timing Constant",       "physical", _NUM, "ps", {"min_value": 0}, "Characteristic timing constant."),
    ("Operating Temperature", "physical", _NUM, "°C", {}, "Nominal operating temperature."),
    ("Supply Voltage",        "physical", _NUM, "V",  {}, "Required supply voltage."),
    ("Power Consumption",     "physical", _NUM, "W",  {"min_value": 0, "default_value": "2000"}, "Electrical power drawn."),
    ("Dark Current",          "qa",       _NUM, "nA", {"min_value": 0}, "Dark current of one unit, as measured."),
    ("Gain",                  "qa",       _NUM, None, {"min_value": 0}, "Gain of one unit, as measured."),
    # server
    ("OS",                    "other",    _CHOICE, None, {"options": ["RedHat", "Debian"], "default_value": "RedHat"}, "Operating system."),
    ("DB",                    "other",    _CHOICE, None, {"options": ["Postgres", "MySQL"], "default_value": "Postgres"}, "Database server."),
    ("Dual Power",            "other",    _BOOL,   None, {"default_value": "true"}, "Redundant (dual) power supply."),
    ("Manufacture Date",      "status",   _DATE,   None, {}, "Date of manufacture (YYYY-MM-DD)."),
    # documentation
    ("Datasheet",             "documentation", _FILE, None, {}, "Manufacturer or design datasheet."),
    ("Photo",                 "documentation", _FILE, None, {}, "Reference photograph."),
    ("Drawing",               "documentation", _FILE, None, {}, "Mechanical or assembly drawing."),
    ("Manual",                "documentation", _FILE, None, {}, "User or maintenance manual."),
    ("Test Report",           "documentation", _FILE, None, {}, "Test or characterisation report."),
]

GROUPS = {
    "Mechanical":    ("Size and mass.", ["Weight", "Length", "Width", "Height"]),
    "Documentation": ("Documents and pictures.", ["Datasheet", "Photo", "Drawing", "Manual", "Test Report"]),
    "Sensor":        ("Measured and nominal sensor properties.",
                      ["Dark Current", "Gain", "Operating Temperature", "Supply Voltage", "Timing Constant"]),
    "DAQ Server":    ("Properties common to DAQ servers.",
                      ["OS", "DB", "Power Consumption", "Dual Power", "Manufacture Date"]),
}


def seed_catalog(created_by=None):
    """Add any missing starter units, definitions and groups. Returns
    (units, definitions, groups) added counts."""
    n_units = n_defs = n_groups = 0
    units = {}
    for symbol, dimension, description in UNITS:
        u, made = Unit.objects.get_or_create(
            symbol=symbol, defaults={"dimension": dimension, "description": description})
        units[symbol] = u
        n_units += made
    for name, category, vtype, unit, extra, description in DEFINITIONS:
        if PropertyDef.objects.filter(name=name).exists():
            continue
        PropertyDef(name=name, category=category, value_type=vtype,
                    unit=units[unit] if unit else None, description=description,
                    created_by=created_by, **extra).save()
        n_defs += 1
    for name, (description, members) in GROUPS.items():
        g, made = PropertyGroup.objects.get_or_create(
            name=name, defaults={"description": description, "created_by": created_by})
        if made:
            g.properties.set(PropertyDef.objects.filter(name__in=members))
            n_groups += 1
    return n_units, n_defs, n_groups
