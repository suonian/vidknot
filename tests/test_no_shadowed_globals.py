"""A function that reads a name before it binds it raises
UnboundLocalError when the line that reads it is reached.

The recorded run deselects the one test that judges it, so a break
inside that judge cannot turn the run red. This cycle it did not: the
recorded run reported 638 passed and 0 failed while the suite as a
whole was red, because the excluded test bound a local name that
shadowed the module-level function it called earlier in the same
function. The recorded run could not see it, and the test that could
see it was the one the run excluded.

So the check for that class of break has to live inside the run rather
than next to it. This one reads every function in the scope and
reports the names a function reads before it binds them.

Binding a name that is also bound at the module level makes that name
local for the whole function, so the read is not a module-level lookup
but an error. A name that is not bound at the module level is the same
shape of error: the name is local to the function either way, and a
read before the binding has nothing to read.

The reading is a pure function over source text, so it can be proven to
go red on a wrong answer rather than only ever confirming a right one.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The scope of a run, as the scope declaration names it. A function in
# any of these roots can bind a name and then read it too early, so
# every one of them is read.
SCOPE_ROOTS = ("src", "scripts", "tests")

SOURCE_SUFFIX = ".py"


class _ScopeWalker(ast.NodeVisitor):
    """The reads and the bindings of one function scope.

    Nested scopes are not descended into: a name bound inside a nested
    function belongs to that function, not to the one enclosing it, and
    a nested function's own reads are judged in its own scope.
    """

    def __init__(self) -> None:
        self.events: list[tuple[int, int, str, str]] = []
        self.declared_global: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        kind = "bind" if isinstance(node.ctx, (ast.Store, ast.Del)) else "load"
        self.events.append((node.lineno, node.col_offset, kind, node.id))

    def visit_arg(self, node: ast.arg) -> None:
        self.events.append((node.lineno, node.col_offset, "bind", node.arg))

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if isinstance(node.name, str):
            self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.declared_global.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.declared_global.update(node.names)

    def visit_alias(self, node: ast.alias) -> None:
        """An import inside a function binds its name locally.

        `import a.b` binds `a`, `from x import y` binds `y`, and
        `from x import y as z` binds `z`. A star import binds names
        that cannot be named from here, so it is left alone: the names
        it brings in are not knowable at this level.
        """
        name = (node.asname or node.name).split(".")[0]
        if name == "*":
            return None
        self.events.append((node.lineno, node.col_offset, "bind", name))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """A nested function's name binds in the enclosing function.

        The body is not descended into: that body has its own scope,
        and its names are judged when the nested function itself is
        read. The name of the nested function, though, is bound in the
        scope being read, so a read of it placed before the definition
        is the same shape of error this check exists for.
        """
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        return None

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """A nested class's name binds in the enclosing function.

        The class body is not descended into: that body has its own
        namespace, and a name bound in it is an attribute of the class,
        not a local of the enclosing function. The name of the class
        itself, though, is bound in the scope being read.
        """
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        return None

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension_scope(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension_scope(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension_scope(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension_scope(node)

    def _visit_comprehension_scope(self, node: ast.AST) -> None:
        """Read a comprehension as the scope it is.

        A comprehension has a scope of its own: the target binds there,
        not in the function, and the element expression is evaluated
        there too. Only the outermost iterable is evaluated in the
        enclosing scope, so that is the only part read here. Reading
        the target as a binding of the enclosing function would make
        every comprehension look like a shadowing read.
        """
        generators = getattr(node, "generators", [])
        if generators:
            self.visit(generators[0].iter)
        return None


class _ModuleNameCollector(ast.NodeVisitor):
    """The names a module binds at its own level.

    Function and class bodies are not descended into, because a name
    bound there belongs to that scope rather than to the module, and a
    comprehension has a scope of its own.
    """

    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.names.add(node.id)

    def visit_alias(self, node: ast.alias) -> None:
        self.names.add((node.asname or node.name).split(".")[0])

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names.add(node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.names.add(node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.names.add(node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return None

    def visit_comprehension(self, node: ast.comprehension) -> None:
        return None

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if isinstance(node.name, str):
            self.names.add(node.name)
        self.generic_visit(node)


def _all_functions(tree: ast.AST) -> list[ast.AST]:
    """Every function in a module, nested ones and methods included."""
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(node)
    return found


def _function_findings(func: ast.AST, module_names: set[str]) -> list[str]:
    """The names one function reads before it binds them."""
    walker = _ScopeWalker()
    for statement in getattr(func, "body", []):
        walker.visit(statement)

    arguments = getattr(func, "args", None)
    if arguments is not None:
        for group in (
            list(arguments.posonlyargs)
            + list(arguments.args)
            + list(arguments.kwonlyargs)
            + ([arguments.vararg] if arguments.vararg else [])
            + ([arguments.kwarg] if arguments.kwarg else [])
        ):
            walker.events.append((group.lineno, group.col_offset, "bind", group.arg))

    # A read on the same line as a binding comes first: the right hand
    # side of an assignment is evaluated before the assignment happens,
    # so `total = total + 1` reads a name it has not bound yet.
    events = sorted(
        walker.events,
        key=lambda event: (event[0], 0 if event[2] == "load" else 1, event[1]),
    )

    findings: list[str] = []
    bound = {event[3] for event in events if event[2] == "bind"}
    for name in sorted(bound - walker.declared_global):
        first_load = next(
            (index for index, event in enumerate(events) if event[3] == name and event[2] == "load"),
            None,
        )
        first_bind = next(
            (index for index, event in enumerate(events) if event[3] == name and event[2] == "bind"),
            None,
        )
        if first_load is None or first_bind is None:
            continue
        if first_load < first_bind:
            if name in module_names:
                findings.append(
                    "%s reads %r before it binds it, and %r is a module-level name"
                    % (getattr(func, "name", "<lambda>"), name, name)
                )
            else:
                findings.append(
                    "%s reads %r before it binds it" % (getattr(func, "name", "<lambda>"), name)
                )
    return findings


def shadowed_reads(source: str) -> list[str]:
    """Every read-before-bind in one module's source.

    A name bound by a function is local for the whole function, so a
    read placed before the binding is an UnboundLocalError rather than
    a lookup.
    """
    tree = ast.parse(source)
    collector = _ModuleNameCollector()
    for statement in tree.body:
        collector.visit(statement)
    module_names = collector.names

    findings: list[str] = []
    for func in _all_functions(tree):
        findings.extend(_function_findings(func, module_names))
    return findings


def _scope_sources() -> list[tuple[str, str]]:
    """Every source file inside the scope, with its path."""
    sources: list[tuple[str, str]] = []
    for root in SCOPE_ROOTS:
        base = ROOT / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*%s" % SOURCE_SUFFIX)):
            if "__pycache__" in path.parts:
                continue
            sources.append((str(path.relative_to(ROOT)), path.read_text(encoding="utf-8")))
    return sources


def test_no_function_in_the_scope_reads_a_name_before_it_binds_it() -> None:
    """No function may read a name it has not bound yet.

    The judge of the recorded run is deselected in that run, so a break
    inside it is invisible to the number the receipt publishes. This
    check is inside the run, and it reads every function in the scope.
    """
    findings: list[str] = []
    for relative, source in _scope_sources():
        for finding in shadowed_reads(source):
            findings.append("%s: %s" % (relative, finding))
    assert not findings, (
        "these functions read a name they have not bound yet, which is an "
        "UnboundLocalError waiting for the line that reaches it:\n"
        + "\n".join(findings)
    )


def test_a_read_before_the_binding_is_caught() -> None:
    """Mutation proof: the read before the binding must be reported.

    This is the shape the recorded run could not see: the function
    calls a module-level function under one name and then binds that
    same name locally, so the call reads a local that does not exist
    yet.
    """
    source = (
        "def helper(value):\n"
        "    return value\n"
        "\n"
        "def caller():\n"
        "    result = helper(1)\n"
        "    helper = 1\n"
        "    return result + helper\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before the binding was not reported; findings were: %s" % findings
    )


def test_a_read_after_the_binding_is_not_reported() -> None:
    """Mutation proof: binding first and reading after is not a finding.

    The same name, bound before it is read, is a local throughout and
    that is what the author meant. Reporting it would make the check
    noisy enough to be ignored.
    """
    source = (
        "def helper(value):\n"
        "    return value\n"
        "\n"
        "def caller():\n"
        "    helper = 1\n"
        "    return helper + 1\n"
    )
    findings = shadowed_reads(source)
    assert not any("helper" in finding for finding in findings), (
        "a read after the binding was reported; findings were: %s" % findings
    )


def test_a_name_the_function_never_binds_is_not_reported() -> None:
    """Mutation proof: reading a module-level name is not a finding.

    A function that only reads a module-level name is doing an ordinary
    lookup. The name becomes local only if the function binds it, and
    this one does not.
    """
    source = (
        "def helper(value):\n"
        "    return value\n"
        "\n"
        "def caller():\n"
        "    return helper(1)\n"
    )
    findings = shadowed_reads(source)
    assert not findings, (
        "a plain module-level lookup was reported; findings were: %s" % findings
    )


def test_a_name_declared_global_is_not_reported() -> None:
    """Mutation proof: a name declared global is not local.

    The declaration says the name is not this function's, so reading it
    before binding it is a module-level lookup and not an error.
    """
    source = (
        "def helper(value):\n"
        "    return value\n"
        "\n"
        "def caller():\n"
        "    global helper\n"
        "    result = helper(1)\n"
        "    return result\n"
    )
    findings = shadowed_reads(source)
    assert not any("helper" in finding for finding in findings), (
        "a name declared global was reported; findings were: %s" % findings
    )


def test_the_check_is_not_green_while_the_comparison_returns_nothing() -> None:
    """Negative control: a comparison that never complains must fail.

    The check above only means something if it can complain. This holds
    a comparison that reports no finding at all against the same source
    the real check reads, so a rule that had been quietly emptied out
    would turn this red rather than leaving the suite green.
    """
    source = (
        "def helper(value):\n"
        "    return value\n"
        "\n"
        "def caller():\n"
        "    result = helper(1)\n"
        "    helper = 1\n"
        "    return result + helper\n"
    )

    def never_complains(_source: str) -> list[str]:
        return []

    assert not never_complains(source), (
        "the negative control returned a finding, so it is not the control it "
        "claims to be"
    )
    assert shadowed_reads(source), (
        "the real check did not find the read before the binding, so the "
        "control proves nothing about it"
    )


def test_an_import_read_before_the_import_is_caught() -> None:
    """Mutation proof: a function-local import binds a local name.

    An import inside a function makes the imported name local to that
    function for its whole body, so reading it before the import
    statement is an UnboundLocalError rather than a lookup. This check
    reads that binding form, so the read before the binding is
    reported.
    """
    source = (
        "def caller():\n"
        "    value = os.path.join('a', 'b')\n"
        "    import os\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("os" in finding for finding in findings), (
        "a read before a function-local import was not reported; findings "
        "were: %s" % findings
    )


def test_a_from_import_read_before_the_import_is_caught() -> None:
    """Mutation proof: `from x import y` binds y locally as well.

    The bound name is the imported one, not the module it came from,
    so `from pathlib import Path` makes `Path` local and a read of
    `Path` before that statement is the same shape of error.
    """
    source = (
        "def caller():\n"
        "    value = Path('.')\n"
        "    from pathlib import Path\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("Path" in finding for finding in findings), (
        "a read before a function-local from-import was not reported; "
        "findings were: %s" % findings
    )


def test_an_import_aliased_to_another_name_is_caught() -> None:
    """Mutation proof: the bound name of an aliased import is the alias.

    `import pathlib as p` binds `p`, so a read of `p` before the
    statement is the error, while `pathlib` itself is never local.
    """
    source = (
        "def caller():\n"
        "    value = p.join('a')\n"
        "    import pathlib as p\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("'p'" in finding for finding in findings), (
        "a read before an aliased function-local import was not reported; "
        "findings were: %s" % findings
    )


def test_a_nested_function_read_before_its_definition_is_caught() -> None:
    """Mutation proof: a nested function's name binds in its parent.

    The name of a function defined inside another function is bound in
    the enclosing function, so calling it before the definition is an
    UnboundLocalError.
    """
    source = (
        "def caller():\n"
        "    value = helper()\n"
        "    def helper():\n"
        "        return 1\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before a nested function's definition was not reported; "
        "findings were: %s" % findings
    )


def test_a_nested_class_read_before_its_definition_is_caught() -> None:
    """Mutation proof: a nested class's name binds in its parent.

    The name of a class defined inside another function is bound in
    the enclosing function, so using it before the definition is an
    UnboundLocalError.
    """
    source = (
        "def caller():\n"
        "    value = Holder()\n"
        "    class Holder:\n"
        "        pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("Holder" in finding for finding in findings), (
        "a read before a nested class's definition was not reported; "
        "findings were: %s" % findings
    )


def test_a_name_bound_in_a_class_body_is_not_local_to_the_function() -> None:
    """Mutation proof: a class body is its own namespace.

    A name bound in the body of a class is an attribute of that class,
    not a local of the function the class is written in. Reading such a
    name is a lookup that fails with NameError when it is absent, not
    an UnboundLocalError, so it is not a finding.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    class Holder:\n"
        "        helper = 1\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert not any("helper" in finding for finding in findings), (
        "a name bound in a class body was treated as local to the "
        "enclosing function; findings were: %s" % findings
    )


def test_a_star_import_is_not_treated_as_a_binding() -> None:
    """Mutation proof: a star import's names are not knowable here.

    `from x import *` binds names that cannot be read off this level,
    so the check must not treat the star as the name of a local.
    """
    source = (
        "def caller():\n"
        "    value = join('a')\n"
        "    from os.path import *\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert not any("*" in finding for finding in findings), (
        "a star import was treated as a named binding; findings were: %s"
        % findings
    )
