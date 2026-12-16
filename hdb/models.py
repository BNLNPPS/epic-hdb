"""
Hardware Database (HDB) models.
Three primary domains: Component Catalog, Component Inventory, Design.
Supporting: Institution, Location, Ownership, Property catalog and values, Logs.
Groups use Django's built-in auth.Group.
"""

import datetime
import hashlib
import math
import uuid
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.contrib.auth.models import User, Group
from django.utils import timezone


# ---------------------------------------------------------------------------
# Supporting tables
# ---------------------------------------------------------------------------

class Institution(models.Model):
    """
    Top-level site anchor (BNL, CERN, Fermilab, …).
    Locations belong to an institution, enabling multi-site inventory tracking.
    """
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    name         = models.CharField(max_length=128, unique=True)
    abbreviation = models.CharField(max_length=16,  blank=True)
    country      = models.CharField(max_length=64,  blank=True)
    city         = models.CharField(max_length=64,  blank=True)
    url          = models.URLField(blank=True)
    description  = models.TextField(blank=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.abbreviation if self.abbreviation else self.name

    class Meta:
        ordering = ["name"]


class Location(models.Model):
    """
    Physical location hierarchy within an institution:
    building → room → cabinet → shelf.
    Every location is anchored to exactly one Institution.
    """
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    LOCATION_TYPES = [
        ("building", "Building"),
        ("room",     "Room"),
        ("cabinet",  "Cabinet"),
        ("shelf",    "Shelf"),
        ("other",    "Other"),
    ]
    name          = models.CharField(max_length=128)
    location_type = models.CharField(max_length=16, choices=LOCATION_TYPES, default="room")
    # Mandatory -- every location is anchored to exactly one institution (see
    # the class docstring), so this can never be left blank. PROTECT rather
    # than CASCADE/SET_NULL: deleting an Institution that still has
    # Locations attached would either silently orphan them (impossible now
    # that this is required) or wipe out inventory location history, so it's
    # blocked instead until the locations are reassigned or removed first.
    institution   = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="locations"
    )
    # null/blank stay True -- parent is still optional (most Locations have
    # none, e.g. every top-level Building). PROTECT rather than SET_NULL:
    # deleting a Building that still has Rooms parented to it used to
    # silently orphan them (parent reset to NULL, no warning) even though
    # the Rooms' own items were unaffected -- same "don't lose location
    # history by surprise" reasoning as institution above. A Room (or any
    # location) with no children of its own is unaffected and still
    # deletes/reparents freely.
    parent = models.ForeignKey(
        "self", null=True, blank=True,
        on_delete=models.PROTECT, related_name="children"
    )
    description = models.TextField(blank=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.validate_hierarchy()
        super().save(*args, **kwargs)

    # Required type of the parent for each hierarchical location type:
    # building (top level) > room > cabinet > shelf. "other" is the
    # escape hatch: no constraints on it (optional parent, of any type).
    PARENT_TYPE = {"room": "building", "cabinet": "room", "shelf": "cabinet"}

    def validate_hierarchy(self):
        """Enforce the building > room > cabinet > shelf hierarchy.

        - a building has no parent (it is top level);
        - a room's parent must be a building, a cabinet's a room, a
          shelf's a cabinet -- and the parent is mandatory;
        - the parent must be in the same institution;
        - "other" locations are unconstrained;
        - changing a location's type or parent must not leave any of its
          existing children with the wrong kind of parent.
        Raises django.core.exceptions.ValidationError."""
        from django.core.exceptions import ValidationError
        required = self.PARENT_TYPE.get(self.location_type)
        parent = self.parent if self.parent_id else None
        label = dict(self.LOCATION_TYPES).get(self.location_type, self.location_type)
        if self.location_type == "building" and parent is not None:
            raise ValidationError("A building is top level and cannot have a parent location.")
        if required:
            if parent is None:
                raise ValidationError(f"A {label.lower()} must belong to a {required}: choose a parent {required}.")
            if parent.location_type != required:
                raise ValidationError(
                    f"The parent of a {label.lower()} must be a {required}, "
                    f"but {parent.name!r} is a {parent.location_type}.")
        if parent is not None:
            if self.pk and parent.pk == self.pk:
                raise ValidationError("A location cannot be its own parent.")
            if self.institution_id and parent.institution_id != self.institution_id:
                raise ValidationError("The parent location must be in the same institution.")
        if self.pk and not self._state.adding:
            for child in type(self).objects.filter(parent_id=self.pk):
                need = self.PARENT_TYPE.get(child.location_type)
                if need and need != self.location_type:
                    raise ValidationError(
                        f"{child.name!r} ({child.location_type}) is inside this location and "
                        f"needs a {need} as its parent; move or retype it first.")
                if self.institution_id and child.institution_id != self.institution_id:
                    raise ValidationError(f"{child.name!r} is in a different institution.")

    def clean(self):
        super().clean()
        self.validate_hierarchy()

    # Inventory items may only be placed in a room or in something inside
    # one (a cabinet or shelf -- the hierarchy guarantees those sit under a
    # room), never directly in a building. An "other" location counts only
    # if it sits somewhere under a room.
    ITEM_TYPES = ("room", "cabinet", "shelf")

    def can_hold_items(self):
        """True if inventory items may be stored at this location."""
        if self.location_type in self.ITEM_TYPES:
            return True
        if self.location_type == "other":
            node, hops = self.parent if self.parent_id else None, 0
            while node is not None and hops < 20:
                if node.location_type == "room":
                    return True
                node, hops = (node.parent if node.parent_id else None), hops + 1
        return False

    @classmethod
    def item_locations(cls):
        """All locations where items may be stored (see can_hold_items),
        ordered by name -- for the location pickers of inventory forms.
        Computed from one query, no per-row lookups."""
        locs = list(cls.objects.select_related("institution").order_by("name"))
        by_pk = {l.pk: l for l in locs}

        def under_room(l):
            node, hops = by_pk.get(l.parent_id), 0
            while node is not None and hops < 20:
                if node.location_type == "room":
                    return True
                node, hops = by_pk.get(node.parent_id), hops + 1
            return False

        return [l for l in locs if l.location_type in cls.ITEM_TYPES
                or (l.location_type == "other" and under_room(l))]

    def full_path(self):
        """Return slash-separated path: Institution / Building / Room / …
        institution is a required field, so it's always there to anchor
        the path -- no None-guard needed."""
        parts = []
        node = self
        while node is not None:
            parts.append(node.name)
            node = node.parent
        parts.append(str(self.institution))
        return " / ".join(reversed(parts))

    def __str__(self):
        return self.full_path()

    class Meta:
        ordering = ["name"]


# ---------------------------------------------------------------------------
# Property catalog: units, property definitions, groups
#
# The catalog is curated by admins (Django admin, "catalog admin" model
# permissions). Operators never create catalog entries; they attach existing
# ones to components, instances and designs (see ComponentProperty,
# InstanceValue, DesignProperty below).
# ---------------------------------------------------------------------------

VALUE_TEXT, VALUE_NUMBER, VALUE_CHOICE, VALUE_BOOLEAN, VALUE_DATE, VALUE_FILE, VALUE_LINK = (
    "text", "number", "choice", "boolean", "date", "file", "link")

VALUE_TYPE_CHOICES = [
    (VALUE_TEXT,    "Text"),
    (VALUE_NUMBER,  "Number"),
    (VALUE_CHOICE,  "Choice"),
    (VALUE_BOOLEAN, "Yes / No"),
    (VALUE_DATE,    "Date"),
    (VALUE_FILE,    "File"),
    (VALUE_LINK,    "Link (URL)"),
]

# Value types that keep their value in the text column.
TEXT_LIKE_TYPES = (VALUE_TEXT, VALUE_CHOICE, VALUE_LINK)

# Which typed column holds the value of each value type.
VALUE_COLUMN = {
    VALUE_TEXT:    "value_text",
    VALUE_CHOICE:  "value_text",
    VALUE_LINK:    "value_text",
    VALUE_NUMBER:  "value_number",
    VALUE_BOOLEAN: "value_bool",
    VALUE_DATE:    "value_date",
    VALUE_FILE:    "value_file",
}


def format_number(x):
    """Plain decimal text for a float: 2000.0 -> '2000', 0.45 -> '0.45',
    1e6 -> '1000000' (never scientific notation)."""
    if x is None:
        return ""
    text = format(Decimal(repr(float(x))).normalize(), "f")
    return "0" if text in ("-0", "") else text


class Unit(models.Model):
    """A measurement unit, picked from a controlled list when a numeric
    property is defined. Values are always entered in the property's unit;
    there is no conversion. `dimension` (length, mass, ...) only groups units
    so that the admin can be warned when two properties of the same dimension
    use different units (their values would not be comparable)."""
    id          = models.CharField(max_length=36, primary_key=True, editable=False)
    symbol      = models.CharField(max_length=16, unique=True)
    dimension   = models.CharField(max_length=32, blank=True)
    description = models.CharField(max_length=128, blank=True)

    def clean(self):
        super().clean()
        self.symbol = (self.symbol or "").strip()
        if not self.symbol:
            raise ValidationError({"symbol": "A unit needs a symbol."})
        if not self._state.adding:
            old = type(self).objects.filter(pk=self.pk).first()
            if old and (old.symbol != self.symbol or old.dimension != self.dimension) \
                    and self.propertydef_set.exists():
                raise ValidationError(
                    f"Unit {old.symbol!r} is used by property definitions; its symbol and "
                    f"dimension are locked. Create a new unit instead.")

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.symbol

    class Meta:
        ordering = ["dimension", "symbol"]


class PropertyDef(models.Model):
    """One entry of the property catalog ("Weight", "OS", "Datasheet").

    The value type and the unit are locked as soon as the definition is
    attached to anything, so a stored number can never silently change its
    meaning. Choice options and numeric limits may change only if every
    stored value still satisfies the new definition (checked on save).
    A definition that is attached anywhere cannot be deleted (the FKs are
    PROTECT); `retired` hides it from the picker instead."""
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    CATEGORY_CHOICES = [
        ("physical",       "Physical"),
        ("documentation",  "Documentation"),
        ("qa",             "QA"),
        ("lattice",        "Lattice"),
        ("safety",         "Safety"),
        ("maintenance",    "Maintenance"),
        ("design",         "Design"),
        ("status",         "Status"),
        ("other",          "Other"),
    ]
    name          = models.CharField(max_length=128, unique=True)
    category      = models.CharField(max_length=32, choices=CATEGORY_CHOICES, default="other")
    description   = models.TextField(blank=True)
    value_type    = models.CharField(max_length=16, choices=VALUE_TYPE_CHOICES, default=VALUE_TEXT)
    unit          = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.PROTECT)
    options       = models.JSONField(default=list, blank=True,
                                     help_text="Allowed values, for Choice properties only (a JSON list of strings).")
    min_value     = models.FloatField(null=True, blank=True)
    max_value     = models.FloatField(null=True, blank=True)
    default_value = models.CharField(max_length=256, blank=True,
                                     help_text="Pre-filled when the property is attached to a component; "
                                               "an ordinary value afterwards.")
    retired       = models.BooleanField(default=False,
                                        help_text="Hidden from the picker; existing values are kept.")
    created_by    = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_on    = models.DateTimeField(default=timezone.now, editable=False)
    modified_on   = models.DateTimeField(auto_now=True)

    # -- type helpers -------------------------------------------------------

    @property
    def value_column(self):
        return VALUE_COLUMN[self.value_type]

    @property
    def unit_symbol(self):
        return self.unit.symbol if self.unit_id else ""

    def coerce(self, raw):
        """Turn user/API input into a python value of this definition's type.
        Returns None for blank input. Raises ValidationError for input that is
        not a valid value of the type (it does not check limits; see
        validate_value). Values are always expressed in this definition's
        unit, so '0.001kg' is not a number and is rejected."""
        if raw is None:
            return None
        vt = self.value_type
        if vt == VALUE_FILE:
            raise ValidationError(f"{self.name} takes an uploaded file, not text.")
        if vt == VALUE_BOOLEAN:
            if isinstance(raw, bool):
                return raw
            s = str(raw).strip().lower()
            if s == "":
                return None
            if s in ("1", "true", "yes", "y", "on"):
                return True
            if s in ("0", "false", "no", "n", "off"):
                return False
            raise ValidationError(f"{self.name}: enter yes or no.")
        if vt == VALUE_DATE and isinstance(raw, datetime.date):
            return raw
        s = str(raw).strip()
        if s == "":
            return None
        if vt == VALUE_NUMBER:
            try:
                x = float(s)
            except ValueError:
                hint = f" (in {self.unit_symbol}; do not type the unit)" if self.unit_id else ""
                raise ValidationError(f"{self.name}: {s!r} is not a number{hint}.")
            if not math.isfinite(x):
                raise ValidationError(f"{self.name}: {s!r} is not a finite number.")
            return x
        if vt == VALUE_DATE:
            try:
                return datetime.date.fromisoformat(s)
            except ValueError:
                raise ValidationError(f"{self.name}: {s!r} is not a valid date (use YYYY-MM-DD).")
        return s

    @property
    def default_input(self):
        """default_value as a form control expects it."""
        if not self.default_value or self.value_type == VALUE_FILE:
            return ""
        try:
            v = self.coerce(self.default_value)
        except ValidationError:
            return ""
        if v is None:
            return ""
        if self.value_type == VALUE_BOOLEAN:
            return "true" if v else "false"
        if self.value_type == VALUE_NUMBER:
            return format_number(v)
        if self.value_type == VALUE_DATE:
            return v.isoformat()
        return str(v)

    def validate_value(self, v):
        """Check a python value against this definition (type, limits,
        options). Raises ValidationError."""
        if v is None:
            return
        vt = self.value_type
        unit = f" {self.unit_symbol}" if self.unit_id else ""
        if vt == VALUE_NUMBER:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValidationError(f"{self.name}: not a finite number.")
            if self.min_value is not None and v < self.min_value:
                raise ValidationError(f"{self.name} must be at least {format_number(self.min_value)}{unit}.")
            if self.max_value is not None and v > self.max_value:
                raise ValidationError(f"{self.name} must be at most {format_number(self.max_value)}{unit}.")
        elif vt == VALUE_CHOICE:
            if v not in (self.options or []):
                raise ValidationError(
                    f"{self.name}: {v!r} is not one of {', '.join(self.options or [])}.")
        elif vt == VALUE_BOOLEAN:
            if not isinstance(v, bool):
                raise ValidationError(f"{self.name}: enter yes or no.")
        elif vt == VALUE_DATE:
            if not isinstance(v, datetime.date):
                raise ValidationError(f"{self.name}: not a date.")
        elif vt == VALUE_LINK:
            try:
                URLValidator(schemes=["http", "https"])(v)
            except ValidationError:
                raise ValidationError(f"{self.name}: {v!r} is not a valid http(s) URL.")

    # -- validation and locking ---------------------------------------------

    def clean(self):
        super().clean()
        errors = {}
        vt = self.value_type
        if vt != VALUE_NUMBER:
            if self.unit_id:
                errors["unit"] = "Only Number properties have a unit."
            if self.min_value is not None or self.max_value is not None:
                errors["min_value"] = "Only Number properties have limits."
        if (self.min_value is not None and self.max_value is not None
                and self.min_value > self.max_value):
            errors["max_value"] = "The maximum is below the minimum."
        opts = self.options if self.options is not None else []
        if vt == VALUE_CHOICE:
            if (not isinstance(opts, list) or not opts
                    or any(not isinstance(o, str) or not o.strip() for o in opts)
                    or len(set(opts)) != len(opts)):
                errors["options"] = "A Choice property needs a list of distinct, non-empty options."
        elif opts:
            errors["options"] = "Only Choice properties have options."
        if self.default_value and not errors:
            if vt == VALUE_FILE:
                errors["default_value"] = "A File property cannot have a default."
            else:
                try:
                    self.validate_value(self.coerce(self.default_value))
                except ValidationError as e:
                    errors["default_value"] = e.messages
        if errors:
            raise ValidationError(errors)
        self._check_locks()

    def is_attached(self):
        return (ComponentProperty.objects.filter(property_def=self).exists()
                or DesignProperty.objects.filter(property_def=self).exists())

    def _stored_values(self):
        """Every stored (row, python value) for this definition."""
        rows = [
            *ComponentProperty.objects.filter(property_def=self),
            *InstanceValue.objects.filter(component_property__property_def=self),
            *DesignProperty.objects.filter(property_def=self),
        ]
        return [(r, r.get_value()) for r in rows]

    def _check_locks(self):
        """A definition that is attached to anything keeps its value type and
        unit; limits and options may change only if every stored value still
        satisfies the new definition."""
        if self._state.adding:
            return
        old = type(self).objects.filter(pk=self.pk).first()
        if old is None or not self.is_attached():
            return
        if old.value_type != self.value_type:
            raise ValidationError(
                f"{old.name!r} is in use: its value type cannot change. Retire it and "
                f"create a new property instead.")
        if old.unit_id != self.unit_id:
            raise ValidationError(
                f"{old.name!r} is in use: its unit cannot change. Retire it and "
                f"create a new property instead.")
        if (old.min_value, old.max_value, old.options) != (
                self.min_value, self.max_value, self.options):
            bad = 0
            for _row, v in self._stored_values():
                try:
                    self.validate_value(v)
                except ValidationError:
                    bad += 1
            if bad:
                raise ValidationError(
                    f"Cannot change the limits or options of {self.name!r}: "
                    f"{bad} stored value(s) would become invalid.")

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(unit__isnull=True) | models.Q(value_type="number"),
                name="propertydef_unit_only_for_number"),
            models.CheckConstraint(
                condition=(models.Q(min_value__isnull=True, max_value__isnull=True)
                           | models.Q(value_type="number")),
                name="propertydef_limits_only_for_number"),
            models.CheckConstraint(
                condition=(models.Q(min_value__isnull=True) | models.Q(max_value__isnull=True)
                           | models.Q(min_value__lte=models.F("max_value"))),
                name="propertydef_min_not_above_max"),
        ]


class PropertyGroup(models.Model):
    """A named set of catalog entries ("Server", "Mechanical", "Documentation"),
    purely a convenience for the picker: applying a group attaches its
    properties to a component. There is no live link afterwards."""
    id          = models.CharField(max_length=36, primary_key=True, editable=False)
    name        = models.CharField(max_length=128, unique=True)
    description = models.TextField(blank=True)
    properties  = models.ManyToManyField(PropertyDef, blank=True, related_name="groups")
    created_by  = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_on  = models.DateTimeField(default=timezone.now, editable=False)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]


# ---------------------------------------------------------------------------
# Abstract base: ownership + timestamps
# ---------------------------------------------------------------------------

class OwnedModel(models.Model):
    owner_user      = models.ForeignKey(User,  null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    owner_group     = models.ForeignKey(Group, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    group_writeable = models.BooleanField(default=False)
    created_by      = models.ForeignKey(User,  null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_on      = models.DateTimeField(default=timezone.now, editable=False)
    modified_by     = models.ForeignKey(User,  null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    modified_on     = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


# ---------------------------------------------------------------------------
# Cross-domain: property values and LogEntry
#
# Three value tables share the same typed columns (TypedValue):
#   ComponentProperty  a catalog property attached to a component; holds the
#                      component's value (the default its instances inherit),
#                      or a fixed value that instances cannot override.
#   InstanceValue      one instance's override of a component property.
#   DesignProperty     a plain value on a design (no inheritance).
# The effective value of a property on an instance is the override if there
# is one, else the component's value (ComponentInstance.effective_properties).
# All writes go through hdb/properties.py, which checks permissions and logs.
# ---------------------------------------------------------------------------

def _value_constraints(prefix, require_value):
    """CHECK constraints for a typed value table: exactly the column that
    matches value_type may be filled (or, where a value is optional, none).
    value_type is a copy of the definition's type, kept in step by save();
    the type of an attached definition is locked, so it cannot drift."""
    Q = models.Q
    text_empty = Q(value_text="")
    no_number = Q(value_number__isnull=True)
    no_bool = Q(value_bool__isnull=True)
    no_date = Q(value_date__isnull=True)
    file_empty = Q(value_file="") | Q(value_file__isnull=True)
    text_only = ~text_empty & no_number & no_bool & no_date & file_empty
    number_only = text_empty & Q(value_number__isnull=False) & no_bool & no_date & file_empty
    bool_only = text_empty & no_number & Q(value_bool__isnull=False) & no_date & file_empty
    date_only = text_empty & no_number & no_bool & Q(value_date__isnull=False) & file_empty
    file_only = text_empty & no_number & no_bool & no_date & ~file_empty
    ok = (
        (Q(value_type__in=list(TEXT_LIKE_TYPES)) & text_only)
        | (Q(value_type=VALUE_NUMBER) & number_only)
        | (Q(value_type=VALUE_BOOLEAN) & bool_only)
        | (Q(value_type=VALUE_DATE) & date_only)
        | (Q(value_type=VALUE_FILE) & file_only)
    )
    if not require_value:
        ok = ok | (text_empty & no_number & no_bool & no_date & file_empty)
    return [models.CheckConstraint(condition=ok, name=f"{prefix}_value_matches_type")]


class TypedValue(models.Model):
    """Abstract base: one value, held in the column that matches the type of
    the property definition. Concrete classes provide definition()."""
    value_type   = models.CharField(max_length=16, choices=VALUE_TYPE_CHOICES, editable=False)
    value_text   = models.TextField(blank=True, default="")
    value_number = models.FloatField(null=True, blank=True)
    value_bool   = models.BooleanField(null=True, blank=True)
    value_date   = models.DateField(null=True, blank=True)
    value_file   = models.FileField(upload_to="property_files/", null=True, blank=True)

    class Meta:
        abstract = True

    def definition(self):
        raise NotImplementedError

    def _type(self):
        return self.value_type or self.definition().value_type

    def get_value(self):
        """The python value (str, float, bool, date, FieldFile) or None."""
        vt = self._type()
        if vt in TEXT_LIKE_TYPES:
            return self.value_text or None
        if vt == VALUE_NUMBER:
            return self.value_number
        if vt == VALUE_BOOLEAN:
            return self.value_bool
        if vt == VALUE_DATE:
            return self.value_date
        return self.value_file if self.value_file else None

    def has_value(self):
        return self.get_value() is not None

    def set_value(self, v):
        """Store a python value (already coerced), clearing the other columns."""
        self.value_text = ""
        self.value_number = None
        self.value_bool = None
        self.value_date = None
        col = VALUE_COLUMN[self._type()]
        if col == "value_file":
            if v is not None:
                self.value_file = v
            return
        self.value_file = None
        setattr(self, col, "" if (col == "value_text" and v is None) else v)

    def assign(self, raw):
        """Set the value from user/API input (string, number, bool, date);
        blank clears it. Raises ValidationError."""
        d = self.definition()
        v = d.coerce(raw)
        d.validate_value(v)
        self.set_value(v)

    def display(self):
        """The value as text, without the unit."""
        v = self.get_value()
        if v is None:
            return ""
        vt = self._type()
        if vt == VALUE_NUMBER:
            return format_number(v)
        if vt == VALUE_BOOLEAN:
            return "Yes" if v else "No"
        if vt == VALUE_DATE:
            return v.isoformat()
        if vt == VALUE_FILE:
            return v.name.replace("property_files/", "", 1)
        return str(v)

    def input_value(self):
        """The value as a form control expects it (what <input> / <select>
        is pre-filled with)."""
        v = self.get_value()
        if v is None:
            return ""
        vt = self._type()
        if vt == VALUE_BOOLEAN:
            return "true" if v else "false"
        if vt == VALUE_FILE:
            return ""
        return self.display()

    @property
    def is_image(self):
        """True for an uploaded file that a browser can show as a picture."""
        if self._type() != VALUE_FILE or not self.value_file:
            return False
        return self.value_file.name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"))

    def _check_value(self):
        d = self.definition()
        expected = VALUE_COLUMN[d.value_type]
        filled = {
            "value_text":   bool(self.value_text),
            "value_number": self.value_number is not None,
            "value_bool":   self.value_bool is not None,
            "value_date":   self.value_date is not None,
            "value_file":   bool(self.value_file),
        }
        stray = [c for c, f in filled.items() if f and c != expected]
        if stray:
            raise ValidationError(
                f"{d.name} is a {d.get_value_type_display()} property; "
                f"a value was supplied in the wrong form.")
        v = self.get_value()
        if v is not None and d.value_type != VALUE_FILE:
            d.validate_value(v)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.value_type = self.definition().value_type
        self._check_value()
        old_file = None
        if not self._state.adding:
            old_file = (type(self).objects.filter(pk=self.pk)
                        .values_list("value_file", flat=True).first())
        super().save(*args, **kwargs)
        new_file = self.value_file.name if self.value_file else ""
        if old_file and old_file != new_file:
            # A replaced file must not linger on disk.
            self.value_file.storage.delete(old_file)


class ComponentProperty(TypedValue):
    id           = models.CharField(max_length=36, primary_key=True, editable=False)
    component    = models.ForeignKey("Component", on_delete=models.CASCADE, related_name="properties")
    property_def = models.ForeignKey(PropertyDef, on_delete=models.PROTECT, related_name="component_values")
    # Fixed: the value belongs to the component and every instance inherits
    # it unchanged; instances cannot override it. Only a catalog admin may
    # correct it afterwards (hdb.properties.set_component_value).
    fixed        = models.BooleanField(default=False)
    created_on   = models.DateTimeField(default=timezone.now, editable=False)
    modified_on  = models.DateTimeField(auto_now=True)

    def definition(self):
        return self.property_def

    def save(self, *args, **kwargs):
        if self._state.adding and self.property_def.retired:
            raise ValidationError(f"{self.property_def.name!r} is retired and cannot be attached.")
        if self.fixed:
            if not self.has_value():
                raise ValidationError(f"{self.property_def.name}: a fixed property needs a value.")
            if not self._state.adding and self.instance_values.exists():
                raise ValidationError(
                    f"{self.property_def.name}: {self.instance_values.count()} instance(s) override "
                    f"this property; remove the overrides before making it fixed.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.component.name}: {self.property_def.name}"

    class Meta:
        ordering = ["property_def__name"]
        constraints = [
            models.UniqueConstraint(fields=["component", "property_def"],
                                    name="componentproperty_unique_per_component"),
            *_value_constraints("componentproperty", require_value=False),
        ]


class InstanceValue(TypedValue):
    """One instance's own value for a property its component carries."""
    id                 = models.CharField(max_length=36, primary_key=True, editable=False)
    instance           = models.ForeignKey("ComponentInstance", on_delete=models.CASCADE, related_name="overrides")
    component_property = models.ForeignKey(ComponentProperty, on_delete=models.PROTECT, related_name="instance_values")
    created_on         = models.DateTimeField(default=timezone.now, editable=False)
    modified_on        = models.DateTimeField(auto_now=True)

    def definition(self):
        return self.component_property.property_def

    def save(self, *args, **kwargs):
        cp = self.component_property
        if self.instance.component_id != cp.component_id:
            raise ValidationError(
                f"{cp.property_def.name} belongs to {cp.component.name!r}, "
                f"not to this instance's component.")
        if cp.fixed:
            raise ValidationError(f"{cp.property_def.name} is fixed by the component; it cannot be overridden.")
        if not self.has_value():
            raise ValidationError(f"{cp.property_def.name}: an override needs a value "
                                  f"(delete the override to go back to the component's value).")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.instance}: {self.component_property.property_def.name}"

    class Meta:
        ordering = ["component_property__property_def__name"]
        constraints = [
            models.UniqueConstraint(fields=["instance", "component_property"],
                                    name="instancevalue_unique_per_instance"),
            *_value_constraints("instancevalue", require_value=True),
        ]


class DesignProperty(TypedValue):
    id           = models.CharField(max_length=36, primary_key=True, editable=False)
    design       = models.ForeignKey("Design", on_delete=models.CASCADE, related_name="properties")
    property_def = models.ForeignKey(PropertyDef, on_delete=models.PROTECT, related_name="design_values")
    created_on   = models.DateTimeField(default=timezone.now, editable=False)
    modified_on  = models.DateTimeField(auto_now=True)

    def definition(self):
        return self.property_def

    def save(self, *args, **kwargs):
        if self._state.adding and self.property_def.retired:
            raise ValidationError(f"{self.property_def.name!r} is retired and cannot be attached.")
        if not self.has_value():
            raise ValidationError(f"{self.property_def.name}: a value is required.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.design.name}: {self.property_def.name}"

    class Meta:
        ordering = ["property_def__name"]
        constraints = [
            models.UniqueConstraint(fields=["design", "property_def"],
                                    name="designproperty_unique_per_design"),
            *_value_constraints("designproperty", require_value=True),
        ]


@receiver(post_delete, sender=ComponentProperty, dispatch_uid="hdb_cp_file_cleanup")
@receiver(post_delete, sender=InstanceValue, dispatch_uid="hdb_iv_file_cleanup")
@receiver(post_delete, sender=DesignProperty, dispatch_uid="hdb_dp_file_cleanup")
def _delete_value_file(sender, instance, **kwargs):
    """Django does not remove the file of a deleted row (including rows
    deleted by a cascade); do it here so nothing is left on disk."""
    if instance.value_file:
        instance.value_file.delete(save=False)


class EffectiveProperty:
    """One line of an instance's property panel: the component's property
    plus the instance's override of it, if any."""
    def __init__(self, component_property, override=None):
        self.component_property = component_property
        self.override = override

    @property
    def definition(self):
        return self.component_property.property_def

    @property
    def fixed(self):
        return self.component_property.fixed

    @property
    def is_overridden(self):
        return self.override is not None

    @property
    def row(self):
        """The row that supplies the effective value."""
        return self.override if self.override is not None else self.component_property

    @property
    def value(self):
        return self.row.get_value()

    def display(self):
        return self.row.display()

    @property
    def unit_symbol(self):
        return self.definition.unit_symbol

    @property
    def input_value(self):
        return self.row.input_value()

    @property
    def is_image(self):
        return self.row.is_image

    @property
    def file(self):
        return self.row.value_file if self.definition.value_type == VALUE_FILE and self.row.value_file else None


class LogEntry(models.Model):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    TOPIC_CHOICES = [
        ("",             "General"),
        ("installation", "Installation"),
        ("inventory",    "Inventory"),
        ("components",   "Components"),
        ("user",         "User"),
        ("design",       "Design"),
        ("maintenance",  "Maintenance"),
        ("inspection",   "Inspection"),
        ("repair",       "Repair"),
        ("decommission", "Decommission"),
        ("other",        "Other"),
    ]
    topic      = models.CharField(max_length=32, choices=TOPIC_CHOICES, blank=True, default="")
    entry      = models.TextField()
    attachment = models.FileField(upload_to="log_attachments/", null=True, blank=True)
    logged_by  = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="hdb_log_entries")
    timestamp  = models.DateTimeField(default=timezone.now)

    component          = models.ForeignKey("Component",         null=True, blank=True, on_delete=models.CASCADE, related_name="log_entries")
    component_instance = models.ForeignKey("ComponentInstance", null=True, blank=True, on_delete=models.CASCADE, related_name="log_entries")
    design             = models.ForeignKey("Design",            null=True, blank=True, on_delete=models.CASCADE, related_name="log_entries")

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.timestamp:%Y-%m-%d}] {self.entry[:60]}"

    class Meta:
        ordering = ["-timestamp"]


# ---------------------------------------------------------------------------
# Domain 1 — Component Catalog
# ---------------------------------------------------------------------------

class TechnicalSystem(models.Model):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    name        = models.CharField(max_length=64, unique=True)
    description = models.TextField(blank=True)
    group       = models.ForeignKey(
        Group, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="technical_systems",
        help_text="Django auth Group responsible for this technical system.",
    )

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]


class Source(models.Model):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    name          = models.CharField(max_length=256, unique=True)
    contact_email = models.EmailField(blank=True)
    url           = models.URLField(blank=True)
    address       = models.TextField(blank=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]


class Component(OwnedModel):
    id               = models.CharField(max_length=36, primary_key=True, editable=False)
    name             = models.CharField(max_length=256)
    alternate_name   = models.CharField(max_length=256, blank=True)
    model_number     = models.CharField(max_length=128, blank=True)
    description      = models.TextField(blank=True)
    project          = models.CharField(max_length=64,  blank=True, default="ePIC")
    technical_system = models.ForeignKey(TechnicalSystem, null=True, blank=True, on_delete=models.SET_NULL, related_name="components")
    sources          = models.ManyToManyField(Source, through="ComponentSource", blank=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        old_ts_id = None
        if not self._state.adding:
            old_ts_id = (type(self).objects.filter(pk=self.pk)
                         .values_list("technical_system_id", flat=True).first())
        super().save(*args, **kwargs)
        if old_ts_id != self.technical_system_id and not self._state.adding:
            # Instances copy technical_system from their component. Keep
            # the ones that were still inheriting (same as the old value,
            # or blank) in step, so system filters don't drift.
            ComponentInstance.objects.filter(
                component_id=self.pk,
            ).filter(
                models.Q(technical_system_id=old_ts_id) | models.Q(technical_system_id__isnull=True)
            ).update(technical_system_id=self.technical_system_id)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]
        unique_together = [("name", "project")]


class ComponentSource(models.Model):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    ROLE_CHOICES = [
        ("vendor",       "Vendor"),
        ("manufacturer", "Manufacturer"),
        ("both",         "Vendor & Manufacturer"),
    ]
    component   = models.ForeignKey(Component, on_delete=models.CASCADE)
    source      = models.ForeignKey(Source,    on_delete=models.CASCADE)
    part_number = models.CharField(max_length=128, blank=True)
    cost        = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    role        = models.CharField(max_length=16, choices=ROLE_CHOICES, default="vendor")
    description = models.TextField(blank=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.source.name} → {self.component.name}"

    class Meta:
        unique_together = [("component", "source")]


# ---------------------------------------------------------------------------
# Domain 2 — Component Inventory
# ---------------------------------------------------------------------------

class ComponentInstance(OwnedModel):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    tag              = models.CharField(max_length=128, blank=True)
    serial_number    = models.CharField(max_length=128, blank=True)
    component        = models.ForeignKey(Component,       on_delete=models.PROTECT,  related_name="instances")
    technical_system = models.ForeignKey(TechnicalSystem, null=True, blank=True, on_delete=models.SET_NULL, related_name="component_instances")
    # Required: a physical item always has a location (even "at the
    # manufacturer" or "in transit" is one) -- NOT NULL in the database,
    # enforced for every write path by validate_location() below.
    # on_delete=PROTECT (not SET_NULL): deleting a Location that still has
    # instances stored there is blocked instead of silently orphaning them.
    location         = models.ForeignKey(Location,        on_delete=models.PROTECT, related_name="instances")
    description      = models.TextField(blank=True)

    def save(self, *args, **kwargs):
        """Inherit technical_system from component if not explicitly set."""
        if not self.id:
            self.id = str(uuid.uuid4())
        if self.technical_system_id is None and self.component_id:
            self.technical_system = self.component.technical_system
        self.validate_location()
        super().save(*args, **kwargs)

    def validate_location(self):
        """Enforce the location rules for an inventory item.

        - A physical item always has a location, so it can't be saved
          without one (the column is NOT NULL as well; this gives a proper
          ValidationError instead of a database IntegrityError).
        - The location must be suitable -- a room, or a cabinet/shelf in
          one -- checked when the item is created or moved, not on every
          save, so a legacy row already sitting in a building can still
          have unrelated fields edited until someone moves it.

        Called from save() -- so every write path (web, admin, hdb_client,
        scripts) is covered -- and from clean(), so the admin form reports
        the problem instead of failing with an error page. Raises
        django.core.exceptions.ValidationError."""
        if self.location_id is None:
            raise ValidationError(
                "An inventory item always needs a location: choose a room "
                "(or a cabinet or shelf in one).")
        old = None
        if not self._state.adding:
            old = (type(self).objects.filter(pk=self.pk)
                   .values_list("location_id", flat=True).first())
        if self._state.adding or old != self.location_id:
            if not self.location.can_hold_items():
                raise ValidationError(
                    f"Items can only be stored in a room (or a cabinet or shelf in one); "
                    f"{self.location.name!r} is a {self.location.location_type}.")

    def clean(self):
        super().clean()
        self.validate_location()

    def effective_properties(self):
        """The property panel of this instance: one EffectiveProperty per
        property its component carries, each with this instance's override
        (if any). The value shown is the override, else the component's."""
        cps = list(self.component.properties
                   .select_related("property_def__unit").all())
        overrides = {o.component_property_id: o
                     for o in self.overrides.select_related("component_property").all()}
        out = [EffectiveProperty(cp, overrides.get(cp.pk)) for cp in cps]
        return sorted(out, key=lambda e: e.definition.name.lower())

    def __str__(self):
        label = self.tag or str(self.pk)[:8]
        return f"{label} ({self.component.name})"

    class Meta:
        ordering = ["component", "-created_on"]


# ---------------------------------------------------------------------------
# Domain 3 — Designs
# ---------------------------------------------------------------------------

# DesignTemplateElement.child_template lets one template nest another as a
# placeholder, mirroring how DesignElement.child_design does the same for
# real Designs (see that model). A template can never contain itself, at any
# depth -- it's a real physical constraint, not just a data-hygiene rule: an
# assembly cannot be one of its own sub-assemblies. DesignTemplateElement.save()
# enforces this unconditionally (every write path -- web view, admin,
# hdb_client, a raw script -- goes through it), and DesignTemplate.nesting_levels
# below is bounded by the same TEMPLATE_NESTING_MAX_DEPTH as read-time
# defense-in-depth, in case a row is ever created by something that bypasses
# .save() entirely (bulk_create, raw SQL).
TEMPLATE_NESTING_MAX_DEPTH = 10


class DesignTemplate(OwnedModel):
    """
    Reusable blueprint for a Design. A template is owned by a GROUP only
    (owner_group) -- it deliberately has no owner_user: nobody personally
    owns a blueprint. The person who instantiates it becomes the owner_user
    of the resulting Design (see _instantiate_design in views_web.py). Template elements reference either a
    catalog Component or another DesignTemplate as *placeholders* -- they
    say "this assembly needs 4 SiPMs" or "this assembly needs 144
    Half-Staves", not specific serialized items. When a user instantiates a
    template, a real Design is created with one DesignElement per
    placeholder (recursively instantiating a child Design for every nested
    sub-template placeholder too -- see design_list in views_web.py); the
    editing tools on the design detail page then let the owning group
    replace each leaf placeholder with an actual ComponentInstance from the
    inventory as the physical assembly is built.
    """
    # Remove the inherited OwnedModel.owner_user column (Django abstract-field
    # removal): templates are group-owned only.
    owner_user = None

    id = models.CharField(max_length=36, primary_key=True, editable=False)
    name        = models.CharField(max_length=256, unique=True)
    description = models.TextField(blank=True)
    project     = models.CharField(max_length=64, blank=True, default="ePIC")
    product_component = models.ForeignKey(
        Component, null=True, blank=True, on_delete=models.SET_NULL, related_name="product_of_templates",
        help_text="Catalog Component representing one built/assembled instance of this "
                   "template -- e.g. the 'BTOF Stavelet' template's product_component is the "
                   "'BTOF Stavelet' Component, so a physically completed stavelet can be "
                   "tracked as a ComponentInstance like any other part. Independent of "
                   "nesting: set this whether or not this template is ALSO used as another "
                   "template's child_template placeholder -- the two are unrelated concerns "
                   "(one is 'what do I contain', the other is 'what am I, once built').",
    )

    # -- Source-file provenance -----------------------------------------
    # Populated automatically by DesignClient.load_templates_from_yaml()
    # on every load (whether or not the load actually changed anything --
    # a no-op re-load still re-stamps these, so they always describe the
    # most recent load attempt, not just the load that created the row).
    # Blank for templates created any other way (create_template() called
    # directly with no file behind it, e.g. from the MCP server or a
    # script). None of this is enforced -- a template can still be edited
    # or created without going through a file at all -- it's a record of
    # "if this came from a file, here's exactly which one", used by
    # `hdb verify-template` to detect drift between a tracked YAML file
    # and what's actually live. See client/README.md.
    source_path = models.CharField(
        max_length=512, blank=True, default="",
        help_text="Path to the YAML file this template was last loaded from, as given to "
                   "load-template (relative to the repo root when the file is inside a git "
                   "checkout, otherwise as passed).",
    )
    source_sha256 = models.CharField(
        max_length=64, blank=True, default="",
        help_text="SHA-256 of source_path's exact file content at the time of the most "
                   "recent load. Compared against the file's current hash by "
                   "`hdb verify-template` to tell 'file changed since last load' apart from "
                   "'database was edited some other way'.",
    )
    source_git_commit = models.CharField(
        max_length=40, blank=True, default="",
        help_text="`git rev-parse HEAD` of the repository containing source_path, captured "
                   "at load time on a best-effort basis (blank if the file isn't inside a "
                   "git checkout, or git isn't available). Describes the repo state the load "
                   "was run from -- NOT a guarantee source_path itself was committed at that "
                   "commit; a dirty working tree at load time still records HEAD, so treat "
                   "this as 'roughly when/where', not as a cryptographic proof by itself -- "
                   "source_sha256 is the one that's exact.",
    )

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    def descendant_template_ids(self, _seen=None):
        """Set of every DesignTemplate id reachable from this template by
        following child_template edges, at any depth (this template's own
        id is never included). Used by would_create_cycle() to check
        whether a proposed child_template link would let this template
        reach itself again.

        `_seen` guards recursion: bounded by TEMPLATE_NESTING_MAX_DEPTH and
        by never re-descending into an id already visited on this path, so
        this can't loop forever even if a cycle somehow already exists
        (see the module comment above -- should be impossible via .save(),
        this is the read-time backstop).
        """
        seen = _seen if _seen is not None else {self.pk}
        if len(seen) > TEMPLATE_NESTING_MAX_DEPTH:
            return set()
        result = set()
        for element in self.elements.select_related("child_template"):
            child_id = element.child_template_id
            if child_id and child_id not in seen:
                result.add(child_id)
                result |= element.child_template.descendant_template_ids(seen | {child_id})
        return result

    def would_create_cycle(self, candidate_child):
        """True if adding `candidate_child` as a (direct, or via further
        nesting, indirect) sub-template of this template would let this
        template reach itself again -- i.e. candidate_child IS this
        template, or this template already appears somewhere in
        candidate_child's own descendant tree. A physical assembly can
        never contain itself at any depth; callers (DesignTemplateElement
        .save(), the "Add Placeholder" view) must check this BEFORE saving
        a child_template link, not just guard against it at read time."""
        if candidate_child.pk == self.pk:
            return True
        return self.pk in candidate_child.descendant_template_ids()

    def can_nest(self, candidate_child):
        """True if `candidate_child` is a legal sub-template placeholder for
        this template: not a cycle (see would_create_cycle), same project
        (nesting a sub-assembly from an unrelated project has no physical
        meaning -- `project` is a real, load-bearing field elsewhere too,
        e.g. Component's name+project uniqueness), and same owner_group
        (the group that owns a template is responsible for everything
        physically built into it, at every level -- a BTOF assembly can't
        be built out of a BEMC group's sub-assembly). All three are
        independent reasons to reject a candidate; this is the single
        place that combines them, used by both the "Add Placeholder"
        dropdown (UI convenience) and DesignTemplateElement.clean() (the
        actual enforcement -- a dropdown is trivially bypassable)."""
        if self.would_create_cycle(candidate_child):
            return False
        if candidate_child.project != self.project:
            return False
        if candidate_child.owner_group_id != self.owner_group_id:
            return False
        return True

    @property
    def nesting_levels(self):
        """Depth of the nested sub-template structure this template
        describes, via DesignTemplateElement.child_template. A template
        made up entirely of leaf components (no placeholder that nests
        another template) returns 1; each additional level of sub-template
        nesting beneath it adds 1.

        Bounded by TEMPLATE_NESTING_MAX_DEPTH, plus a `seen` set (by
        template id) as the same read-time defense-in-depth described in
        the module comment above -- write-time validation should already
        make a cycle impossible.
        """
        def _depth(template, seen):
            if template.pk in seen or len(seen) >= TEMPLATE_NESTING_MAX_DEPTH:
                return 0
            seen = seen | {template.pk}
            deepest_child = 0
            for element in template.elements.select_related("child_template"):
                if element.child_template_id:
                    deepest_child = max(deepest_child, _depth(element.child_template, seen))
            return 1 + deepest_child

        return _depth(self, set())

    def is_complete(self, _memo=None):
        """True if every placeholder anywhere in this template's subtree
        resolves to either a catalog Component or a nested DesignTemplate
        that is itself complete -- i.e. nothing beneath this template is
        still waiting on a YAML file that hasn't been uploaded yet (see
        DesignTemplateElement.child_template_name and
        resolve_pending_template_references() below).

        Computed on demand rather than stored: cheap (bounded by
        TEMPLATE_NESTING_MAX_DEPTH, same as nesting_levels/
        breadcrumb_ancestors above) and can never go stale the way a
        cached column would need explicit invalidation to avoid. `_memo`
        caches by template id within one call so a template reused in
        several places (a "diamond") is only walked once. Resolved
        child_template edges are already guaranteed acyclic by
        would_create_cycle at write time, so straightforward recursion
        with memoization is safe -- no separate cycle guard needed here.
        """
        memo = _memo if _memo is not None else {}
        if self.pk in memo:
            return memo[self.pk]
        complete = True
        for element in self.elements.select_related('child_template'):
            if element.component_id is not None:
                continue
            if element.child_template_id is None:
                complete = False
                break
            if not element.child_template.is_complete(memo):
                complete = False
                break
        memo[self.pk] = complete
        return complete

    def pending_placeholders(self):
        """This template's OWN placeholders (not recursing into nested
        sub-templates) that are still waiting on a template name that
        hasn't been uploaded yet. Used on the template detail page to
        tell a viewer exactly which name(s) are missing, rather than just
        that something, somewhere, isn't complete -- see is_complete()."""
        return [
            el for el in self.elements.all()
            if el.child_template_id is None and el.child_template_name
        ]

    def subsystem_fingerprint(self):
        """A single hash summarizing this template AND every template
        beneath it (via descendant_template_ids()), derived from each
        one's own source_sha256 -- see client/README.md's "Provenance and
        drift detection". Answers "is this whole subtree, as a unit, the
        same as some other known state" without losing the per-template
        precision source_sha256 already provides -- this is a summary
        computed FROM that vector, not a replacement for it (see the
        `hdb subsystem-hash` CLI command).

        Returns None if this template isn't complete (see is_complete())
        -- a fingerprint of a subtree that's still waiting on an
        un-uploaded sub-template would describe a provisional, half-built
        state, not a real one; there's nothing meaningful to compare it
        against. Like is_complete(), computed fresh on every call rather
        than stored, so it can never go stale the way a cached column
        would -- if a descendant's source_sha256 changes (a re-load with
        new content) or the tree structure itself changes, the very next
        call already reflects that.

        Otherwise returns:
            {
              "fingerprint": <sha256 hex digest>,
              "templates": [{"name": str, "source_sha256": str}, ...],
                  # this template + every descendant, name-sorted -- the
                  # exact, ordered input the fingerprint was computed from
              "missing_provenance": [str, ...],
                  # names, if any, of templates in this subtree that have
                  # never been loaded via load_templates_from_yaml() (an
                  # empty source_sha256 -- e.g. created via seed_hdb or
                  # directly in admin/shell). Their "" hash still
                  # contributes deterministically to the fingerprint, but
                  # a fingerprint that includes one of these isn't backed
                  # by a tracked file for that piece -- it can't tell you
                  # "matches version X of the YAML", only "matches what
                  # was here last time you fingerprinted it".
            }

        Ordering (name-sorted) and format ("name:source_sha256" pairs,
        joined with "|") are fixed and internal -- don't parse the digest
        input back out of this; compare "fingerprint" values directly, or
        diff "templates" lists element-by-element for exactly which piece
        changed.
        """
        if not self.is_complete():
            return None
        ids = {self.pk} | self.descendant_template_ids()
        templates = list(
            DesignTemplate.objects.filter(pk__in=ids).order_by("name")
        )
        digest_input = "|".join(f"{t.name}:{t.source_sha256}" for t in templates)
        return {
            "fingerprint": hashlib.sha256(digest_input.encode()).hexdigest(),
            "templates": [{"name": t.name, "source_sha256": t.source_sha256} for t in templates],
            "missing_provenance": [t.name for t in templates if not t.source_sha256],
        }

    def parent_templates(self):
        """Distinct DesignTemplates that reference this one as a
        child_template placeholder in one (or more) of their elements,
        ordered by name for deterministic display. Zero parents means
        this template is a nesting root; more than one means this
        template is shared -- nested as a sub-assembly inside more than
        one different parent template (the "diamond" shape explicitly
        allowed by would_create_cycle, e.g. a common bracket template
        used by two otherwise-unrelated assemblies)."""
        parent_ids = self.parent_elements.values_list("template_id", flat=True).distinct()
        return list(DesignTemplate.objects.filter(pk__in=parent_ids).order_by("name"))

    def breadcrumb_ancestors(self, _seen=None):
        """This template's ancestor chain, root-first, as a list of
        {'template': DesignTemplate, 'alternatives': [DesignTemplate, ...]}
        dicts -- used to render the template detail page's breadcrumb.

        Each entry's 'template' is one ancestor on the path from a
        nesting root down to (but not including) this template; its
        'alternatives' are every immediate parent of the NEXT template
        down that same path (that next template being either the
        following entry, or this template itself for the last entry) --
        i.e. every other template that could legally occupy that same
        breadcrumb slot. Nesting is a DAG, not strictly a tree (see
        parent_templates), so there is no single canonical path in
        general; where a template has more than one immediate parent,
        one is picked deterministically (alphabetically first) to
        continue the walk, and the full set is carried along as
        'alternatives' so the UI can offer the others as one-click
        detours rather than silently hiding them.

        Bounded by TEMPLATE_NESTING_MAX_DEPTH, plus a `seen` set, as the
        same read-time defense-in-depth used elsewhere in this class --
        write-time validation (would_create_cycle) should already make a
        cycle impossible, so this is a backstop, not the enforcement.
        """
        seen = _seen if _seen is not None else {self.pk}
        if len(seen) > TEMPLATE_NESTING_MAX_DEPTH:
            return []
        parents = self.parent_templates()
        if not parents:
            return []
        chosen = parents[0]
        if chosen.pk in seen:
            return [{"template": chosen, "alternatives": parents}]
        return chosen.breadcrumb_ancestors(seen | {chosen.pk}) + [
            {"template": chosen, "alternatives": parents}
        ]

    class Meta:
        ordering = ["name"]


class DesignTemplateElement(models.Model):
    """One placeholder line in a DesignTemplate: either a catalog Component
    (a leaf part) or another DesignTemplate (a nested sub-assembly), plus a
    quantity -- exactly one of `component`/`child_template` must be set.
    Validated in three overlapping layers so nothing can slip through:
    clean() (so Django admin's form validation shows a friendly inline
    error before ever attempting to save), save() (which always calls
    clean() first, so the direct-ORM paths used by the web views and
    hdb_client are covered too, not just forms), and a database
    CheckConstraint for the both/neither shape as a backstop against
    anything that bypasses save() entirely (bulk_create, raw SQL). The
    self-nesting-cycle check can only be expressed in Python (it needs to
    walk other rows), so clean()/save() are the sole enforcement for that
    one -- there is no DB-level equivalent. Same for the two scope checks
    a child_template must also pass -- same project, same owner_group as
    the parent template (see DesignTemplate.can_nest) -- since those also
    compare across rows/tables, which a CheckConstraint can't do.
    Deliberately no ComponentInstance reference here -- templates describe
    what kind of parts/sub-assemblies an assembly needs, never specific
    serialized items; those are chosen later on the instantiated Design."""
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    template       = models.ForeignKey(DesignTemplate, on_delete=models.CASCADE, related_name="elements")
    element_name   = models.CharField(max_length=128)
    component      = models.ForeignKey(Component, null=True, blank=True, on_delete=models.PROTECT, related_name="template_memberships")
    child_template = models.ForeignKey(
        DesignTemplate, null=True, blank=True, on_delete=models.PROTECT, related_name="parent_elements",
        help_text="Nested sub-template placeholder, e.g. a Stave's element pointing at the Half-Stave template. "
                   "Left NULL while child_template_name hasn't resolved yet -- see that field and "
                   "resolve_pending_template_references(). PROTECTed rather than SET_NULL once "
                   "resolved: deleting it out from under a placeholder that's set to "
                   "exactly-one-of-component/child_template would leave neither set. Delete the placeholder "
                   "(or repoint it) first, then the template.",
    )
    child_template_name = models.CharField(
        max_length=256, blank=True, default="",
        help_text="For a template-type placeholder, the child_template's name as given in the "
                   "uploaded YAML -- always populated for that placeholder shape, whether or not "
                   "child_template has resolved yet. YAML uploads are asynchronous and order-"
                   "independent: a parent template can be uploaded before the sub-template it "
                   "names exists. When it names a template that isn't in the database yet, "
                   "child_template stays NULL and this field records the intent; "
                   "resolve_pending_template_references() re-attempts the link (with the same "
                   "cycle/project/owner_group validation as an eagerly-resolved reference) after "
                   "every YAML upload, so upload order never matters. See "
                   "DesignTemplate.is_complete()/pending_placeholders() for the reader-facing view "
                   "of what's still outstanding. Left blank for a component-type placeholder.",
    )
    quantity     = models.PositiveIntegerField(default=1)
    description  = models.TextField(blank=True)

    def clean(self):
        if self.quantity is None or self.quantity < 1:
            raise ValidationError("Quantity must be at least 1.")
        has_component     = self.component_id is not None
        is_template_slot  = bool(self.child_template_name)
        if has_component == is_template_slot:  # both set, or neither -- exactly one required
            raise ValidationError(
                "A template placeholder must reference exactly one of component or "
                "child_template (name), not both or neither."
            )
        if self.child_template_id is not None and self.child_template.name != self.child_template_name:
            # Belt-and-suspenders: the two should always be set together by
            # create_template()/resolve_pending_template_references() --
            # this catches a bug in either, rather than silently letting a
            # resolved FK and its recorded name drift apart.
            raise ValidationError(
                f"child_template ({self.child_template.name!r}) doesn't match "
                f"child_template_name ({self.child_template_name!r}) -- these must agree."
            )
        # The three cross-row checks below only apply once child_template has
        # actually resolved -- a still-pending reference (child_template_name
        # set, child_template NULL) can't be validated yet because there's no
        # real template row to check against. resolve_pending_template_
        # references() applies these same checks the moment resolution
        # happens, so nothing here is skipped forever, only deferred.
        if self.child_template_id is None:
            return
        if self.template.would_create_cycle(self.child_template):
            raise ValidationError(
                f"{self.child_template.name!r} can't be added as a sub-template of "
                f"{self.template.name!r} -- a template can never contain itself, "
                f"directly or through further nesting."
            )
        if self.child_template.project != self.template.project:
            raise ValidationError(
                f"{self.child_template.name!r} (project {self.child_template.project!r}) can't be "
                f"nested inside {self.template.name!r} (project {self.template.project!r}) -- "
                f"a sub-assembly must belong to the same project as the template it's nested in."
            )
        if self.child_template.owner_group_id != self.template.owner_group_id:
            child_group  = self.child_template.owner_group.name if self.child_template.owner_group_id else "no group"
            parent_group = self.template.owner_group.name if self.template.owner_group_id else "no group"
            raise ValidationError(
                f"{self.child_template.name!r} (owned by {child_group}) can't be nested inside "
                f"{self.template.name!r} (owned by {parent_group}) -- a sub-assembly must be owned "
                f"by the same group as the template it's nested in."
            )

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        # Auto-derive child_template_name from an already-resolved
        # child_template for any caller that sets the FK directly without
        # also setting the name (direct ORM use, admin, scripts, existing
        # tests) -- one less thing to remember, and keeps the two fields
        # from silently drifting apart for that common case. Callers
        # creating a still-*pending* reference (child_template NULL) must
        # set child_template_name themselves -- there's no FK to derive it
        # from.
        if self.child_template_id and not self.child_template_name:
            self.child_template_name = self.child_template.name
        self.clean()
        super().save(*args, **kwargs)

    def is_pending(self):
        """True if this is a template-type placeholder whose child_template
        hasn't resolved yet -- see child_template_name's help text."""
        return self.child_template_id is None and bool(self.child_template_name)

    def element_type(self):
        return "TEMPLATE" if self.child_template_name else "COMPONENT"

    def __str__(self):
        return f"{self.template.name} / {self.element_name}"

    class Meta:
        ordering = ["element_name"]
        unique_together = [("template", "element_name")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(component__isnull=False, child_template__isnull=True, child_template_name="") |
                    (models.Q(component__isnull=True) & ~models.Q(child_template_name=""))
                ),
                name="designtemplateelement_exactly_one_of_component_or_child_template",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name="designtemplateelement_quantity_at_least_one",
            ),
        ]


def resolve_pending_template_references():
    """Re-attempt to link every DesignTemplateElement that names a
    child_template by string (child_template_name) but hasn't resolved the
    FK yet. YAML uploads are asynchronous and order-independent -- a
    parent template's YAML can be uploaded before the sub-template it
    names exists -- so this is what actually makes that true: called
    after every upload (see hdb_client.designs.DesignClient), it matches
    every pending element against the templates that now exist, purely by
    name. Safe to call repeatedly (a no-op once nothing new resolves) and
    doesn't need to run in any particular order relative to uploads.

    For each pending element, one of three things happens:
      - no template named `child_template_name` exists yet: left
        untouched, still pending.
      - a template with that name exists but fails the same validation an
        eagerly-resolved reference would get (would create a cycle, or a
        project/owner_group mismatch, see DesignTemplate.can_nest): left
        pending, but reported back as a *conflict* rather than an
        ordinary "still waiting" case. This is a meaningfully different
        situation for a human to see -- unlike a name nobody's uploaded
        yet, no future upload will ever make this particular link valid;
        it needs a rename or a scope fix.
      - a template with that name exists and passes validation: the FK is
        linked (via save(), so clean() re-validates the same way an
        eagerly-resolved reference always has) and reported as resolved.

    One pass over the pending set is always sufficient: resolving element
    A only requires a matching template *row* to exist, not for that
    template to itself be complete, and resolving A can't change what any
    other pending element's name matches against. Callers should wrap
    this in transaction.atomic() alongside whatever upload triggered it.

    Returns {"resolved": [...], "conflicts": [...]}, each entry a dict
    identifying the template/element/name involved (and, for a conflict,
    why it was rejected).
    """
    resolved, conflicts = [], []
    pending = DesignTemplateElement.objects.filter(
        child_template__isnull=True,
    ).exclude(child_template_name="").select_related("template")
    for element in pending:
        match = DesignTemplate.objects.filter(name=element.child_template_name).first()
        if match is None:
            continue
        if not element.template.can_nest(match):
            conflicts.append({
                "template": element.template.name,
                "element_name": element.element_name,
                "child_template_name": element.child_template_name,
                "reason": (
                    f"a template named {match.name!r} exists, but can't be nested inside "
                    f"{element.template.name!r} -- it would create a cycle, or its project/"
                    f"owner_group doesn't match. Rename one of them, or fix the scope; "
                    f"re-uploading won't resolve this on its own."
                ),
            })
            continue
        element.child_template = match
        element.save()
        resolved.append({
            "template": element.template.name,
            "element_name": element.element_name,
            "child_template": match.name,
        })
    return {"resolved": resolved, "conflicts": conflicts}


class Design(OwnedModel):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    name        = models.CharField(max_length=256, unique=True)
    description = models.TextField(blank=True)
    project     = models.CharField(max_length=64, blank=True, default="ePIC")
    template    = models.ForeignKey(
        DesignTemplate, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="designs",
        help_text="Template this design was instantiated from, if any.",
    )
    # on_delete=PROTECT, same reasoning as ComponentInstance.location:
    # deleting a Location a Design is currently assembled at shouldn't
    # silently clear that design's assembly location. null=True/blank=True
    # stay, unlike ComponentInstance -- an unset Design.location is a
    # normal, actively-used state (see design_detail's needs_location
    # banner), not something creation ever required in the first place.
    location    = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.PROTECT,
        related_name="designs",
        help_text=(
            "Where this design is being assembled. A design lives in exactly "
            "one place, so placeholder replacement offers only inventory "
            "instances stored at this location."
        ),
    )

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    def descendant_design_ids(self):
        """Set of every Design id reachable from this design by following
        DesignElement.child_design edges, at any depth (this design's own
        id is never included unless a cycle already exists). Iterative with
        a visited set, so it terminates even on a pre-existing cycle."""
        seen, frontier = set(), [self.pk]
        while frontier:
            current = frontier.pop()
            for child_id in (DesignElement.objects.filter(design_id=current)
                             .exclude(child_design__isnull=True)
                             .values_list("child_design_id", flat=True)):
                if child_id not in seen:
                    seen.add(child_id)
                    frontier.append(child_id)
        return seen

    def would_create_cycle(self, candidate_child):
        """True if making `candidate_child` a sub-design of this design
        would let this design reach itself again -- candidate_child IS this
        design, or this design already appears somewhere beneath it. A
        physical assembly can never contain itself at any depth (same rule
        as DesignTemplate.would_create_cycle for templates)."""
        if candidate_child.pk == self.pk:
            return True
        return self.pk in candidate_child.descendant_design_ids()

    class Meta:
        ordering = ["name"]


class DesignElement(models.Model):
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    design             = models.ForeignKey(Design,             on_delete=models.CASCADE,  related_name="elements")
    element_name       = models.CharField(max_length=128)
    component          = models.ForeignKey(Component,         null=True, blank=True, on_delete=models.PROTECT, related_name="design_memberships")
    child_design       = models.ForeignKey(Design,            null=True, blank=True, on_delete=models.PROTECT, related_name="parent_elements")
    quantity           = models.PositiveIntegerField(default=1)
    description        = models.TextField(blank=True)

    def clean(self):
        """An element is either a catalog Component placeholder or a
        sub-design -- exactly one -- with a quantity of at least 1, and a
        design can never contain itself at any depth. Same rules, same
        layers as DesignTemplateElement: clean() (so the admin form shows
        a friendly error), save() (which always calls clean(), covering
        the web views, hdb_client and scripts) and the database
        CheckConstraints in Meta (a backstop for bulk_create/raw SQL). The
        deeper-cycle check needs other rows, so it is Python-only."""
        super().clean()
        if self.quantity is None or self.quantity < 1:
            raise ValidationError("Quantity must be at least 1.")
        if (self.component_id is not None) == (self.child_design_id is not None):
            raise ValidationError(
                "A design element must reference exactly one of component or "
                "child design, not both or neither."
            )
        # design_id is None while a new Design is being created together
        # with its elements (admin inline) -- nothing to walk yet.
        if self.child_design_id is not None and self.design_id is not None:
            if self.design.would_create_cycle(self.child_design):
                raise ValidationError(
                    f"{self.child_design.name!r} can't be a sub-design of "
                    f"{self.design.name!r} -- a design can never contain itself, "
                    f"directly or through further nesting."
                )

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        self.clean()
        super().save(*args, **kwargs)

    def element_type(self):
        return "DESIGN" if self.child_design_id else "COMPONENT"

    def __str__(self):
        return f"{self.design.name} / {self.element_name}"

    class Meta:
        ordering = ["element_name"]
        unique_together = [("design", "element_name")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(component__isnull=False, child_design__isnull=True) |
                    models.Q(component__isnull=True, child_design__isnull=False)
                ),
                name="designelement_exactly_one_of_component_or_child_design",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name="designelement_quantity_at_least_one",
            ),
            models.CheckConstraint(
                condition=(models.Q(child_design__isnull=True) |
                           ~models.Q(child_design=models.F("design"))),
                name="designelement_not_its_own_child",
            ),
        ]


class DesignElementInstance(models.Model):
    """
    One physical inventory item installed into one slot of a design element.
    A DesignElement with quantity N (e.g. "SiPM x 4") accepts up to N of
    these rows, each pointing at a distinct ComponentInstance -- this is what
    lets a multiple-quantity placeholder be filled with N separate serialized
    items instead of a single FK.

    `instance` is unique across the whole table, not just per-element: a
    ComponentInstance is a physical inventory item, and it can only be
    physically present in one design (in one slot of one element) at a
    time -- never in two slots, two elements, or two designs at once. This
    is enforced here at the database level, in addition to the view-level
    checks that keep it out of the placeholder dropdowns of every OTHER
    design once it's installed anywhere. Removing it from its element (row
    deleted) makes it available again everywhere.
    """
    id = models.CharField(max_length=36, primary_key=True, editable=False)
    element  = models.ForeignKey(DesignElement,     on_delete=models.CASCADE, related_name="installed_instances")
    instance = models.ForeignKey(ComponentInstance, on_delete=models.CASCADE, related_name="design_installations", unique=True)

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.element} ← {self.instance}"

    class Meta:
        ordering = ["instance__tag"]

# ---------------------------------------------------------------------------
# User profile extension
# ---------------------------------------------------------------------------

class UserProfile(models.Model):
    """Extends Django's built-in User with HDB-specific attributes."""
    id          = models.CharField(max_length=36, primary_key=True, editable=False)
    user        = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    # Mandatory, same reasoning as Location.institution -- a profile's home
    # institution can't be left blank, and PROTECT blocks deleting an
    # Institution that users still call home instead of silently orphaning
    # them.
    institution = models.ForeignKey(Institution, on_delete=models.PROTECT, related_name='users')

    def save(self, *args, **kwargs):
        if not self.id:
            self.id = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self):
        inst = str(self.institution) if self.institution else '—'
        return f"{self.user.username} @ {inst}"


# ---------------------------------------------------------------------------
# User deletion guard
# ---------------------------------------------------------------------------

def user_owned_objects(user):
    """Everything that still names `user` as its owner_user, as a list of
    (label, queryset) pairs with at least one row -- used by the delete guard
    below and by the admin's delete confirmation page."""
    out = []
    for label, model in (
        ("Components",         Component),
        ("Component instances", ComponentInstance),
        ("Designs",            Design),
    ):
        qs = model.objects.filter(owner_user=user)
        if qs.exists():
            out.append((label, qs))
    return out


from django.db.models import ProtectedError  # noqa: E402
from django.db.models.signals import pre_delete  # noqa: E402
from django.dispatch import receiver  # noqa: E402


@receiver(pre_delete, sender=User, dispatch_uid="hdb_protect_owning_user")
def _protect_owning_user(sender, instance, **kwargs):
    """A user who still owns catalog objects can't be deleted (the FKs are
    SET_NULL, which would silently orphan them). Reassign the objects first."""
    owned = user_owned_objects(instance)
    if owned:
        summary = ", ".join(f"{qs.count()} {label.lower()}" for label, qs in owned)
        raise ProtectedError(
            f"User {instance.username} still owns {summary}; reassign them first.",
            [o for _, qs in owned for o in qs[:5]],
        )
