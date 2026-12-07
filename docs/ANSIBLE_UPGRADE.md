# Ansible Core Upgrade and Templating Hardening Guide

Use this guide when upgrading this repository or a fork to the current supported Ansible release. Re-run the review for each target release: templating and conditional behavior can change between `ansible-core` versions.

## 1. Establish the target

Record the Ansible package and `ansible-core` versions separately. `ansible --version` reports the core version used by the controller. Check the official porting guides from the repository's current supported version through the target version, and review the current configuration, conditional, loop, and filter documentation.

Do not treat a change that makes undefined-variable errors disappear as a compatibility fix. In particular, disabling undefined-variable errors does not convert missing values to useful empty lists or dictionaries, and can hide misspelled variables.

## 2. Audit conditions

Search role task files, handlers, templates, and playbooks for:

- `when` conditions that dereference optional variables or nested keys
- `is defined` combined with later tests that read the same value
- `length`, indexing, `split`, regex, arithmetic, or version comparisons on optional values
- conditions that use an API response before checking its shape
- conditions embedded in Jinja templates that may receive `None`

Make each expression safe on its own. A prior item in a `when` list is not a substitute for making a later expression safe when the value is undefined or has the wrong type. Keep independent `when` checks as separate list items unless they are one logical expression.

Avoid contradictory checks such as:

```yaml
when:
  - value is not defined
  - value is not none
```

If `value` is undefined, the first check is true and the second still refers to the undefined value. Use a safe fallback instead:

```yaml
when: (value | default(none)) is none
```

For a value comparison, default it before using it:

```yaml
when: (build_type | default('')) == 'yum'
```

For nested dictionaries, validate the container or normalize it before accessing keys:

```yaml
when: (settings if settings is mapping else {}).get('enabled', false) | bool
```

## 3. Make loops safe before task conditions run

Ansible must resolve a loop expression to construct the task's items. A task-level `when` does not reliably protect an undefined or `None` loop input. Supply an empty collection for optional loops:

```yaml
loop: "{{ optional_items | default([], true) }}"
```

For dictionary loops:

```yaml
with_dict: "{{ optional_settings | default({}, true) }}"
```

Use these fallbacks only when an absent or null value means “no items.” Add an assertion when the input must be a list or mapping, so an invalid value is not silently treated as empty:

```yaml
- name: Validate optional_items
  assert:
    that:
      - >-
        optional_items is not defined or optional_items is none or
        (optional_items is sequence and optional_items is not string and optional_items is not mapping)
    fail_msg: "optional_items must be a list."
```

`default(value, true)` also substitutes for falsey values such as `false`, `0`, and an empty string. This is useful for optional collections only when those values should mean “empty”; otherwise validate the type before applying the fallback.

When several tasks use the same optional input, normalize it once into a clearly named fact or role variable and loop over that normalized value.

## 4. Validate collection and mapping assignments

Treat user configuration, inventory data, registered API results, and facts as possibly missing, null, or the wrong type.

For list inputs, explicitly reject strings and mappings, which can otherwise be iterable:

```yaml
- name: Validate forward servers
  assert:
    that:
      - >-
        forward_servers is not defined or forward_servers is none or
        (forward_servers is sequence and forward_servers is not string and forward_servers is not mapping)
```

For mapping inputs:

```yaml
- name: Validate settings
  assert:
    that:
      - settings is not defined or settings is none or settings is mapping
```

When iterating over nested settings, use mapping checks and `.get()` defaults rather than dereferencing keys from a possibly null object. Validate list elements or mapping values when later tasks require a particular shape, such as a host-name string or a stanza mapping.

## 5. Guard length checks and preserve scalar values

Before applying `length`, decide whether the value is a string, a collection, or a number. For optional strings where falsey means empty:

```yaml
when: optional_text | default('', true) | length > 0
```

For configuration values that may legitimately be numeric, preserve `0`. Do not use `default('', true)` to decide whether a numeric setting is present. Use a null check and cast only for the length operation:

```yaml
when:
  - (item.value | default(none)) is not none
  - (item.value | default('')) | string | length > 0
```

This keeps values such as `0` eligible to be written to `.conf` files. Review defaults in the value assignment as well as in its `when` condition: a fallback applied while building a loop item may already have changed the value before the condition runs.

For optional values read from API responses, normalize the expected shape before indexing or measuring it. Use a default empty list only when an absent/null response field should mean “no entries”; malformed response types should fail clearly when the API contract requires a list.

## 6. Preserve explicit empty overrides

Use the ordinary `default(fallback)` filter when only an undefined variable should fall back. The second argument `true` also treats an explicitly empty mapping or list as missing.

For example, this can discard an intentional empty override:

```yaml
effective_settings: "{{ override_settings | default(base_settings, true) }}"
```

If an explicit empty mapping means “write nothing,” preserve it and only fall back when the override is not a mapping or is undefined according to the project's intended contract. Add type assertions so a malformed scalar does not silently select the fallback.

## 7. Keep defaults close to the data contract

Role defaults are appropriate for standalone optional role variables. For nested user configuration, avoid assuming a partial default dictionary will merge with the caller's dictionary. Normalize the specific input into a new role-local variable or fact, and use that variable consistently.

There is no global Ansible flag that safely converts arbitrary undefined or null values into empty collections. The undefined-variable configuration controls whether undefined references fail; it does not define an appropriate list or mapping for each input.

## 8. Review and validation checklist

- [ ] Record the target `ansible-core` version and review all intervening porting guides.
- [ ] Search all executable YAML and templates for `length`, indexing, `split`, regex, arithmetic, and nested-key access.
- [ ] Review `when`, `until`, loop expressions, and `set_fact` assignments separately.
- [ ] Confirm loop fallbacks represent the intended behavior for missing and null values.
- [ ] Add type assertions for required lists, mappings, and their elements.
- [ ] Check that false, zero, empty strings, and explicit empty mappings retain their intended meaning.
- [ ] Review values written to `.conf` files to confirm null handling did not erase valid `0` or `false` values.
- [ ] Run YAML/lint or syntax checks supported by the project, then exercise representative roles with the target Ansible version.
- [ ] Include representative inputs with absent, null, empty, and wrong-type optional values where those cases are supported or rejected by contract.

## Official references

- [Ansible Core porting guides](https://docs.ansible.com/projects/ansible-core/devel/porting_guides/)
- [Conditionals](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_conditionals.html)
- [Loops](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_loops.html)
- [Filters, including `default`](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_filters.html)
- [Configuration settings](https://docs.ansible.com/projects/ansible/latest/reference_appendices/config.html)
