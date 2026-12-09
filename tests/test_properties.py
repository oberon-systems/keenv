import string

import pytest
import yaml
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from keenv.config import (
    SWITCHES,
    TTL_CAP,
    expand,
    load_config,
    parse_switch,
    parse_ttl,
    read_env,
)
from keenv.uri import SCHEME, from_entry, parse

FILES = settings(
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

text = st.text(alphabet=st.characters(blacklist_categories=('Cs',)))
names = st.from_regex(r'[A-Za-z_][A-Za-z0-9_]{0,15}', fullmatch=True)
segments = text.filter(lambda part: part and '/' not in part)
fields = segments.filter(lambda part: part.strip())
references = st.builds(
    lambda path, field: parse(SCHEME + '/'.join([*path, field])),
    st.lists(segments, min_size=1, max_size=4), fields,
)
markers = st.text(
    alphabet=string.ascii_letters + string.digits, min_size=12, max_size=24,
).map(lambda tail: 'S3cr3t' + tail)
literals = st.text(
    alphabet=st.characters(
        blacklist_categories=('Cs',), blacklist_characters="'\n\r",
    ),
).filter(lambda value: not value.startswith(SCHEME))


@given(text)
def test_parse_takes_any_text_or_refuses_it(tail):
    try:
        reference = parse(SCHEME + tail)
    except ValueError:
        return
    assert reference.path and all(reference.path)
    assert reference.field and '/' not in reference.field


@given(references)
def test_a_parsed_reference_parses_back_to_itself(reference):
    assert parse(str(reference)) == reference


@given(text, text)
def test_from_entry_takes_any_pair_or_refuses_it(entry, field):
    try:
        reference = from_entry(entry, field)
    except ValueError:
        return
    assert reference.path and all(reference.path)
    assert reference.field


@given(st.integers(min_value=0, max_value=TTL_CAP))
def test_seconds_read_back_in_every_spelling(seconds):
    assert parse_ttl(seconds) == seconds
    assert parse_ttl(str(seconds)) == seconds
    assert parse_ttl(f' {seconds}s ') == seconds
    if seconds % 60 == 0:
        assert parse_ttl(f'{seconds // 60}m') == seconds


@given(st.one_of(text, st.integers()))
def test_a_ttl_is_within_the_cap_or_refused(value):
    try:
        seconds = parse_ttl(value)
    except ValueError:
        return
    assert 0 <= seconds <= TTL_CAP


@given(text)
def test_a_switch_is_yes_or_no_or_refused(value):
    try:
        switch = parse_switch(value)
    except ValueError:
        assert value.strip().lower() not in SWITCHES
        return
    assert switch is SWITCHES[value.strip().lower()]


@given(text.filter(lambda value: '$' not in value))
def test_text_without_a_dollar_expands_to_itself(value):
    assert expand(value, {}) == value


@given(names, text)
def test_an_escaped_dollar_stays_a_dollar(name, value):
    assert expand(f'\\${name}', {name: value}) == f'${name}'


@given(names, text.filter(lambda value: '}' not in value))
def test_an_unset_name_takes_its_default(name, default):
    assert expand(f'${{{name}:-{default}}}', {}) == default


@given(names, text.filter(bool))
def test_a_substituted_value_is_not_expanded_again(name, value):
    assert expand(f'${{{name}}}', {name: value}) == value
    assert expand(f'${name}', {name: value}) == value


@given(names, references, text, text)
@example(name='A', reference=parse('keenv://0/0'), before='\\', after='')
def test_a_reference_is_never_substituted(name, reference, before, after):
    value = f'{before}${{{name}}}{after}'
    try:
        expanded = expand(value, {name: reference})
    except ValueError as exc:
        assert 'never substituted' in str(exc)
        assert str(reference) not in str(exc)
        return
    assert str(reference) not in expanded


@FILES
@given(st.dictionaries(names, literals, max_size=6))
def test_single_quoted_values_read_back_exactly(tmp_path, variables):
    path = tmp_path / '.env'
    path.write_text(
        ''.join(f"{name}='{value}'\n" for name, value in variables.items()),
        encoding='utf-8',
    )
    assert read_env(path)[0] == variables


@FILES
@given(text)
def test_a_dotenv_is_read_or_refused_whatever_it_holds(tmp_path, content):
    path = tmp_path / '.env'
    path.write_text(content, encoding='utf-8')
    try:
        read_env(path)
    except ValueError:
        pass


@FILES
@given(names, markers, st.sampled_from([
    'this is not an assignment',
    '9X=value',
    'X=keenv://only-one-segment',
    'X=keenv://Group//field',
    '# keenv: nope value',
    '# keenv: ttl forever',
    'Y=${REF}',
]))
def test_an_error_never_quotes_another_line(tmp_path, name, marker, bad):
    path = tmp_path / '.env'
    path.write_text(
        f"{name}='{marker}'\nREF=keenv://G/e/password\n{bad}\n",
        encoding='utf-8',
    )
    with pytest.raises(ValueError) as raised:
        read_env(path)
    assert marker not in str(raised.value)


@FILES
@given(text)
def test_a_keenv_yaml_is_read_or_refused_whatever_it_holds(tmp_path, content):
    path = tmp_path / 'keenv.yaml'
    path.write_text(content, encoding='utf-8')
    try:
        load_config(path)
    except ValueError:
        pass


@FILES
@given(st.dictionaries(
    names,
    st.tuples(
        text.filter(lambda entry: entry.strip() and entry.strip('/')),
        text.filter(lambda field: field.strip()),
    ),
    max_size=4,
))
@example(specs={'A': ('0', '0\x850')})
def test_a_keenv_yaml_binds_what_it_says(tmp_path, specs):
    path = tmp_path / 'keenv.yaml'
    document = {'env': {
        name: {'entry': entry, 'field': field}
        for name, (entry, field) in specs.items()
    }}
    # Escaped, so YAML cannot fold a NEL or U+2028 into a space on the way.
    path.write_text(yaml.safe_dump(document), encoding='utf-8')
    bindings = load_config(path).bindings
    assert bindings == {
        name: from_entry(*spec) for name, spec in specs.items()
    }


@FILES
@given(st.dictionaries(text, st.just({'entry': 'G/e', 'field': 'password'}),
                       min_size=1, max_size=3))
def test_a_keenv_yaml_takes_only_names_an_environment_can_hold(
        tmp_path, env,
):
    path = tmp_path / 'keenv.yaml'
    path.write_text(yaml.safe_dump({'env': env}, allow_unicode=True),
                    encoding='utf-8')
    try:
        bindings = load_config(path).bindings
    except ValueError:
        return
    for name in bindings:
        assert name and '=' not in name and '\0' not in name


@pytest.mark.parametrize('separator', ['\x0b', '\x0c', '\x1c', '\x85',
                                       '\u2028', '\u2029'])
def test_a_value_keeps_what_splitlines_would_break_on(tmp_path, separator):
    path = tmp_path / '.env'
    path.write_text(f"A='one{separator}two'\r\nB=three\n", encoding='utf-8')
    assert read_env(path)[0] == {'A': f'one{separator}two', 'B': 'three'}


def test_a_blank_field_is_refused():
    with pytest.raises(ValueError, match='blank field'):
        parse('keenv://Ops/api/ ')


@pytest.mark.parametrize('name', ['', 'A=B', 'A\0B'])
def test_a_name_no_environment_can_hold_is_refused(tmp_path, name):
    path = tmp_path / 'keenv.yaml'
    path.write_text(yaml.safe_dump(
        {'env': {name: {'entry': 'G/e', 'field': 'password'}}},
    ), encoding='utf-8')
    with pytest.raises(ValueError, match='environment variable name'):
        load_config(path)
