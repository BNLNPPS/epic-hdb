"""
The one write path for property values.

Everything that creates, changes or removes a ComponentProperty, InstanceValue
or DesignProperty -- the web views, the API, the seed command, scripts --
goes through the functions below, so that permissions, validation and the
audit log are applied the same way everywhere.

Roles
  operator       a member of the object's owner_group, or a superuser
                 (the same rule the rest of HDB uses; see can_edit_properties)
  catalog admin  a superuser, or a user holding the hdb.change_propertydef
                 permission (e.g. via a group); see is_catalog_admin

What each role may do
  attach / set values / detach (no instance values)   operator
  edit the value of a *fixed* property                catalog admin, reason required
  change the `fixed` flag                             catalog admin, reason required
  detach a fixed property, or one instances override  catalog admin, reason required
  create or change units, definitions, groups         catalog admin (Django admin)

All functions raise django.core.exceptions.PermissionDenied or ValidationError;
views translate them into a 403 or a form message.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from .models import (
    ComponentProperty, DesignProperty, InstanceValue, LogEntry,
    VALUE_FILE,
)


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def is_catalog_admin(user):
    return bool(user and user.is_authenticated
                and (user.is_superuser or user.has_perm("hdb.change_propertydef")))


def can_edit_properties(user, obj):
    """Operator rule for a Component, ComponentInstance or Design: a member
    of its owner_group, or a superuser."""
    if not (user and user.is_authenticated):
        return False
    if user.is_superuser:
        return True
    return bool(obj.owner_group_id) and user.groups.filter(pk=obj.owner_group_id).exists()


def _require_operator(user, obj, what):
    if not can_edit_properties(user, obj):
        raise PermissionDenied(f"You don't have permission to {what}.")


def _require_admin(user, what):
    if not is_catalog_admin(user):
        raise PermissionDenied(f"Only a catalog admin can {what}.")


def _require_reason(reason, what):
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError(f"A reason is required to {what}.")
    return reason


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _show(row_or_none, definition):
    if row_or_none is None or not row_or_none.has_value():
        return "(none)"
    unit = f" {definition.unit_symbol}" if definition.unit_id else ""
    return f"{row_or_none.display()}{unit}"


def _log(user, entry, *, topic, **target):
    LogEntry.objects.create(topic=topic, entry=entry, logged_by=user, **target)


def _log_component(user, component, entry):
    _log(user, entry, topic="components", component=component)


def _log_instance(user, instance, entry):
    _log(user, entry, topic="inventory", component_instance=instance)


def _log_design(user, design, entry):
    _log(user, entry, topic="design", design=design)


# ---------------------------------------------------------------------------
# Filling a row
# ---------------------------------------------------------------------------

def _fill(row, raw, file):
    """Put the user's input into a value row (not saved yet). File properties
    take `file`; every other type takes `raw`."""
    d = row.definition()
    if d.value_type == VALUE_FILE:
        if raw not in (None, ""):
            raise ValidationError(f"{d.name} takes an uploaded file.")
        if file is not None:
            row.value_file = file
    else:
        if file is not None:
            raise ValidationError(f"{d.name} does not take a file.")
        row.assign(raw)


# ---------------------------------------------------------------------------
# Component level
# ---------------------------------------------------------------------------

@transaction.atomic
def attach_property(component, definition, user, raw=None, file=None, fixed=False):
    """Attach a catalog property to a component. A blank value is replaced by
    the definition's default, if it has one (the default is then an ordinary
    value). `fixed` makes the value inherited unchanged by every instance;
    it is set here, once, and can later be changed only by a catalog admin."""
    _require_operator(user, component, "add properties to this component")
    if ComponentProperty.objects.filter(component=component, property_def=definition).exists():
        raise ValidationError(f"{definition.name} is already attached to {component.name}.")
    cp = ComponentProperty(component=component, property_def=definition, fixed=fixed)
    blank = raw is None or str(raw).strip() == ""
    if definition.value_type != VALUE_FILE and blank and definition.default_value:
        raw = definition.default_value
    _fill(cp, raw, file)
    cp.save()
    flag = " (fixed)" if fixed else ""
    _log_component(user, component, f"Property added: {definition.name} = {_show(cp, definition)}{flag}")
    return cp


@transaction.atomic
def attach_group(component, group, user):
    """Attach every property of a group that the component does not have yet
    (retired ones are skipped). Defaults are pre-filled. Safe to repeat.
    Returns the list of newly attached ComponentProperty rows."""
    _require_operator(user, component, "add properties to this component")
    have = set(component.properties.values_list("property_def_id", flat=True))
    added = []
    for d in group.properties.filter(retired=False).order_by("name"):
        if d.pk in have:
            continue
        cp = ComponentProperty(component=component, property_def=d)
        if d.value_type != VALUE_FILE and d.default_value:
            cp.assign(d.default_value)
        cp.save()
        added.append(cp)
    if added:
        _log_component(user, component,
                       f"Property group {group.name!r} applied; added: "
                       + ", ".join(cp.property_def.name for cp in added))
    return added


@transaction.atomic
def set_component_value(cp, user, raw=None, file=None, reason=""):
    """Set or change a component's value. A fixed value can be corrected only
    by a catalog admin, with a reason; the old and new values are logged."""
    comp, d = cp.component, cp.property_def
    _require_operator(user, comp, "edit properties of this component")
    if cp.fixed:
        _require_admin(user, "correct a fixed value")
        reason = _require_reason(reason, "correct a fixed value")
    old = _show(cp, d)
    _fill(cp, raw, file)
    cp.save()
    new = _show(cp, d)
    if new != old or file is not None:
        suffix = f" (fixed value corrected: {reason})" if cp.fixed else ""
        _log_component(user, comp, f"Property changed: {d.name}: {old} -> {new}{suffix}")
    return cp


@transaction.atomic
def set_fixed(cp, fixed, user, reason):
    """Make a component property fixed (instances inherit it unchanged) or
    ordinary again. Catalog admin only. Turning it on is refused while any
    instance overrides the property: remove those overrides first."""
    _require_admin(user, "change whether a property is fixed")
    reason = _require_reason(reason, "change whether a property is fixed")
    if cp.fixed == fixed:
        return cp
    cp.fixed = fixed
    cp.save()   # raises if the property needs a value or has overrides
    _log_component(user, cp.component,
                   f"Property {cp.property_def.name} is now {'fixed' if fixed else 'not fixed'} ({reason})")
    return cp


@transaction.atomic
def detach_property(cp, user, reason=""):
    """Remove a property from a component. An operator may do this only for
    an ordinary property that no instance overrides. A fixed property, or one
    with instance overrides, needs a catalog admin and a reason, and the
    instances' overrides are deleted with it (and logged)."""
    comp, d = cp.component, cp.property_def
    _require_operator(user, comp, "remove properties of this component")
    overrides = list(cp.instance_values.select_related("instance"))
    if cp.fixed or overrides:
        _require_admin(user, "remove a fixed property or one that instances override")
        reason = _require_reason(reason, "remove this property")
    for ov in overrides:
        _log_instance(user, ov.instance,
                      f"Override of {d.name} ({_show(ov, d)}) deleted because the property was removed "
                      f"from the component ({reason})")
        ov.delete()
    shown = _show(cp, d)
    cp.delete()
    extra = f" ({reason})" if reason else ""
    _log_component(user, comp, f"Property removed: {d.name} = {shown}{extra}"
                               + (f"; {len(overrides)} instance override(s) deleted" if overrides else ""))


# ---------------------------------------------------------------------------
# Instance level
# ---------------------------------------------------------------------------

@transaction.atomic
def set_instance_value(instance, cp, user, raw=None, file=None):
    """Give an instance its own value for a property its component carries.
    A blank value removes the override (the instance goes back to the
    component's value). Fixed properties cannot be overridden."""
    _require_operator(user, instance, "edit properties of this instance")
    if cp.component_id != instance.component_id:
        raise ValidationError(f"{cp.property_def.name} does not belong to this instance's component.")
    if cp.fixed:
        raise ValidationError(f"{cp.property_def.name} is fixed by the component and cannot be overridden.")
    d = cp.property_def
    blank = (raw is None or str(raw).strip() == "") and file is None
    if blank:
        reset_instance_value(instance, cp, user)
        return None
    ov = InstanceValue.objects.filter(instance=instance, component_property=cp).first()
    old = _show(ov, d) if ov else f"{_show(cp, d)} (inherited)"
    if ov is None:
        ov = InstanceValue(instance=instance, component_property=cp)
    _fill(ov, raw, file)
    ov.save()
    _log_instance(user, instance, f"Property overridden: {d.name}: {old} -> {_show(ov, d)}")
    return ov


@transaction.atomic
def reset_instance_value(instance, cp, user):
    """Delete the instance's override so it inherits the component's value."""
    _require_operator(user, instance, "edit properties of this instance")
    ov = InstanceValue.objects.filter(instance=instance, component_property=cp).first()
    if ov is None:
        return False
    d = cp.property_def
    shown = _show(ov, d)
    ov.delete()
    _log_instance(user, instance, f"Override of {d.name} removed ({shown}); now inherits {_show(cp, d)}")
    return True


# ---------------------------------------------------------------------------
# Design level
# ---------------------------------------------------------------------------

@transaction.atomic
def set_design_value(design, definition, user, raw=None, file=None):
    """Set a catalog property on a design (plain value, no inheritance).
    A blank value for an existing property removes it."""
    _require_operator(user, design, "edit properties of this design")
    dp = DesignProperty.objects.filter(design=design, property_def=definition).first()
    blank = (raw is None or str(raw).strip() == "") and file is None
    if blank:
        if dp is not None:
            remove_design_value(dp, user)
            return None
        raise ValidationError(f"{definition.name}: a value is required.")
    old = _show(dp, definition) if dp else "(none)"
    if dp is None:
        dp = DesignProperty(design=design, property_def=definition)
    _fill(dp, raw, file)
    dp.save()
    _log_design(user, design, f"Property set: {definition.name}: {old} -> {_show(dp, definition)}")
    return dp


@transaction.atomic
def remove_design_value(dp, user):
    _require_operator(user, dp.design, "edit properties of this design")
    d, design, shown = dp.property_def, dp.design, None
    shown = _show(dp, d)
    dp.delete()
    _log_design(user, design, f"Property removed: {d.name} = {shown}")
