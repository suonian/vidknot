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

Which forms a binding takes

A name becomes local to a function body by more routes than a reader
would guess, and a check that reads some of them is still a check with
a blind spot: the forms it does not read are exactly the ones that go
unnoticed. So the forms are enumerated here, and one test walks the
whole list so that a form added to Python later has to be added to
this file before the check can be called complete.

The forms that make a name local to the enclosing function:

  - `assignment`, `augmented assignment`, `for target`, `with target`,
    `delete target` -- all read as a name bound at a place;
  - `parameter`;
  - `except handler name`;
  - `function local import`, which binds the imported name;
  - `from import`, which binds the imported name;
  - `nested function`, which binds its own name in the enclosing
    function;
  - `nested class`, which binds its own name in the enclosing function;
  - `walrus assignment`, which binds in the enclosing function;
  - `walrus assignment in a comprehension`, which binds in the
    enclosing function too even though the comprehension has a scope of
    its own: PEP 572 gives an assignment expression the scope around
    it, so a read of that name before the comprehension runs is an
    UnboundLocalError rather than a lookup;
  - `type alias`, which binds the alias name, where the interpreter has
    that statement;
  - `match capture`, `match class capture`, `match star capture`,
    `match mapping rest capture`, which each bind a captured name in the
    enclosing function.

The forms that do not, and must not be read as one:

  - `comprehension target`, because a comprehension has a scope of its
    own: the target binds there, and a read of that name outside the
    comprehension is an ordinary lookup;
  - `lambda parameter`, for the same reason;
  - `class body binding`, because a class body is its own namespace;
  - `global declaration`;
  - `wildcard capture`, `case _`, which binds nothing.

How the interpreter is asked

A form that makes a name local is one thing; how that is established
is another. A code object answers it on some versions and not on
others: 3.12 inlines list comprehensions, so from there the
comprehension's iteration variable is listed among the enclosing
scope's local names even though a read of that name outside the
comprehension is still an ordinary lookup of the module-level name.
The interpreter does not behave that way -- a read of that name is
still a lookup on 3.12 and on 3.14 -- so the code object cannot be
asked, and the interpreter is asked by running it instead.

Two questions are asked of each form, and they are different
questions. Whether reading the name before the binding is an error is
asked by running the function, because that is the error this check
predicts: the interpreter either raises UnboundLocalError or it does
not. Whether the form makes the name local to the scope is asked the
same way, with one exception: a parameter is bound before the body
runs, so there is no earlier read that could be wrong, and the scope's
own code object is asked whether the name is one of its parameters.

Where a definition is read

A binding form says where a name becomes local. It does not say
where a name is read, and a definition statement reads names in the
scope that holds it: the decorators, the default values, the class
bases and the class keyword arguments are all evaluated when the
statement runs, in the scope the statement is written in, not in the
scope the statement introduces.

So a name read in a decorator or a default value, before the
enclosing scope binds it, is an UnboundLocalError of exactly the same
shape as the one this check reports, and it sits on a different site.
A walk that reads only the statements of a body does not reach it,
because the decorator and the default are not statements of that
body: they belong to the definition that holds them.

So the read sites are enumerated here too, in the same way, and one
test walks the whole list of them.

An annotation is a read site on some interpreters and not on others.
Before Python 3.14 it is evaluated when the definition runs, unless
the module defers annotations with `from __future__ import
annotations`. From 3.14 on, PEP 649 evaluates annotations lazily, so
an annotation is not read at the definition at all. The check asks
the interpreter which of the two it is, per module, rather than
assuming one.
"""

from __future__ import annotations

import ast
import sys
import types
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The scope of a run, as the scope declaration names it. A function in
# any of these roots can bind a name and then read it too early, so
# every one of them is read.
SCOPE_ROOTS = ("src", "scripts", "tests")

SOURCE_SUFFIX = ".py"

# Every form a binding can take, as data, so the list in the module
# docstring and the list the check reads are one thing rather than two
# that can drift apart.
#
# Each entry is:
#
#   form       the name the docstring calls this form;
#   source     a source that binds a name through that form;
#   scope      the function whose scope the form binds in, judged
#              against that function's own code object;
#   entry      the function to call to reach the form at runtime;
#   name       the name the form binds;
#   local      whether the interpreter makes that name local to the
#              scope, which the interpreter answers in its code object;
#   version    the first Python version whose parser accepts the source.
#
# A form a given interpreter cannot parse is skipped there rather than
# failing the walk, because the interpreter, not the check, is what
# decides which forms exist.
#
# The source of every entry reads the name it binds before the binding
# statement, so a form the check reads correctly reports a finding and
# a form it does not read reports nothing. That is what makes the walk
# below a test of the check rather than a list of examples.
BINDING_FORMS = (
    (
        "assignment",
        "def caller():\n"
        "    value = helper\n"
        "    helper = 1\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "augmented assignment",
        "def caller():\n"
        "    value = helper\n"
        "    helper += 1\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "for target",
        "def caller():\n"
        "    value = helper\n"
        "    for helper in ():\n"
        "        pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "with target",
        "def caller():\n"
        "    value = helper\n"
        "    with open('x') as helper:\n"
        "        pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "delete target",
        "def caller():\n"
        "    value = helper\n"
        "    del helper\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "parameter",
        "def caller(helper):\n"
        "    value = helper\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "except handler name",
        "def caller():\n"
        "    value = helper\n"
        "    try:\n"
        "        pass\n"
        "    except ValueError as helper:\n"
        "        pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "function local import",
        "def caller():\n"
        "    value = os.path.join('a', 'b')\n"
        "    import os\n"
        "    return value\n",
        "caller",
        "caller",
        "os",
        True,
        (3, 0),
    ),
    (
        "from import",
        "def caller():\n"
        "    value = Path('.')\n"
        "    from pathlib import Path\n"
        "    return value\n",
        "caller",
        "caller",
        "Path",
        True,
        (3, 0),
    ),
    (
        "nested function",
        "def caller():\n"
        "    value = helper()\n"
        "    def helper():\n"
        "        return 1\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 0),
    ),
    (
        "nested class",
        "def caller():\n"
        "    value = Holder()\n"
        "    class Holder:\n"
        "        pass\n"
        "    return value\n",
        "caller",
        "caller",
        "Holder",
        True,
        (3, 0),
    ),
    (
        "walrus assignment",
        "def caller():\n"
        "    value = helper\n"
        "    (helper := 1)\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 8),
    ),
    (
        "walrus assignment in a comprehension",
        "def caller():\n"
        "    value = helper\n"
        "    return [(helper := 1) for _ in range(3)]\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 8),
    ),
    (
        "type alias",
        "def caller():\n"
        "    value = helper\n"
        "    type helper = int\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 12),
    ),
    (
        "match capture",
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case helper:\n"
        "            pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 10),
    ),
    (
        "match class capture",
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case Holder() as helper:\n"
        "            pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 10),
    ),
    (
        "match star capture",
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case [first, *helper]:\n"
        "            pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 10),
    ),
    (
        "match mapping rest capture",
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case {**helper}:\n"
        "            pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        True,
        (3, 10),
    ),
    (
        "comprehension target",
        "def caller():\n"
        "    value = [helper for helper in items]\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        False,
        (3, 0),
    ),
    (
        "lambda parameter",
        "def caller():\n"
        "    value = lambda helper: helper\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        False,
        (3, 0),
    ),
    (
        "class body binding",
        "def caller():\n"
        "    value = helper\n"
        "    class Holder:\n"
        "        helper = 1\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        False,
        (3, 0),
    ),
    (
        "global declaration",
        "def caller():\n"
        "    global helper\n"
        "    value = helper(1)\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        False,
        (3, 0),
    ),
    (
        "nonlocal declaration",
        "def caller():\n"
        "    helper = 1\n"
        "    def inner():\n"
        "        nonlocal helper\n"
        "        return helper\n"
        "    inner()\n"
        "    return helper\n",
        "inner",
        "caller",
        "helper",
        False,
        (3, 0),
    ),
    (
        "wildcard capture",
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case _:\n"
        "            pass\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        False,
        (3, 10),
    ),
)

# Every site where a definition statement reads a name in the scope
# that holds the definition, as data, so the list in the module
# docstring and the list the check reads are one thing rather than two
# that can drift apart.
#
# Each entry is:
#
#   site       the name the docstring calls this site;
#   source     a source that reads a name at that site, before the
#              enclosing scope binds it;
#   scope      the function whose scope the read happens in, judged
#              against that function's own code object;
#   entry      the function to call to reach the site at runtime;
#   name       the name the site reads;
#   version    the first Python version whose interpreter reads the
#              site this way.
#
# A site a given interpreter does not read this way is skipped there
# rather than failing the walk, because the interpreter, not the
# check, is what decides how a site is read.
#
# The source of every entry reads the name before the binding
# statement, so a site the check reads correctly reports a finding and
# a site it does not read reports nothing. That is what makes the walk
# below a test of the check rather than a list of examples.
#
# The annotation sites are the ones whose reading the interpreter
# decides: before 3.14 an annotation is read when the definition runs,
# and from 3.14 on it is not read there at all.
READ_SITES = (
    (
        "function decorator",
        "def caller():\n"
        "    @helper\n"
        "    def inner():\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "function default value",
        "def caller():\n"
        "    def inner(value=helper):\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "function keyword-only default value",
        "def caller():\n"
        "    def inner(*, value=helper):\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "lambda default value",
        "def caller():\n"
        "    value = lambda argument=helper: argument\n"
        "    helper = 1\n"
        "    return value\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "class decorator",
        "def caller():\n"
        "    @helper\n"
        "    class Holder:\n"
        "        pass\n"
        "    helper = 1\n"
        "    return Holder\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "class base",
        "def caller():\n"
        "    class Holder(helper):\n"
        "        pass\n"
        "    helper = 1\n"
        "    return Holder\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "class keyword argument",
        "def caller():\n"
        "    class Holder(metaclass=helper):\n"
        "        pass\n"
        "    helper = 1\n"
        "    return Holder\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "function argument annotation",
        "def caller():\n"
        "    def inner(value: helper):\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
    (
        "function return annotation",
        "def caller():\n"
        "    def inner() -> helper:\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n",
        "caller",
        "caller",
        "helper",
        (3, 0),
    ),
)


def _assignment_targets(node: ast.AST) -> list[ast.Name]:
    """The names an assignment expression binds in the enclosing scope.

    An assignment expression inside a comprehension binds in the
    scope around the comprehension, not in the comprehension's own
    scope, so the name it binds is local to the enclosing function.

    A lambda has a scope of its own: an assignment expression in a
    lambda body binds there, so that body is not read here. Its
    default values are evaluated where the lambda is defined, so an
    assignment expression in one of those does bind in the enclosing
    scope and is read here.
    """
    targets: list[ast.Name] = []
    stack: list[ast.AST] = list(ast.iter_child_nodes(node))
    while stack:
        current = stack.pop()
        if isinstance(current, ast.Lambda):
            stack.extend(ast.iter_child_nodes(current.args))
            continue
        if isinstance(current, ast.NamedExpr) and isinstance(current.target, ast.Name):
            targets.append(current.target)
        stack.extend(ast.iter_child_nodes(current))
    return targets


class _ScopeWalker(ast.NodeVisitor):
    """The reads and the bindings of one function scope.

    Nested scopes are not descended into: a name bound inside a nested
    function belongs to that function, not to the one enclosing it, and
    a nested function's own reads are judged in its own scope.
    """

    def __init__(self, read_annotations: bool = False) -> None:
        self.events: list[tuple[int, int, str, str]] = []
        self.declared_global: set[str] = set()
        # Whether an annotation is read as a load of the scope that
        # holds the definition. Whether it is depends on the
        # interpreter and on the module, so the caller decides it.
        self.read_annotations = read_annotations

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
        """A nested function's name binds in its parent.

        The body is not descended into: that body has its own scope,
        and its names are judged when the nested function itself is
        read. The name of the nested function, though, is bound in the
        scope being read, so a read of it placed before the definition
        is the same shape of error this check exists for.

        The decorator and the default values are not part of the body
        and are not part of the nested function's own scope either:
        both are evaluated in the scope that holds the definition, at
        the moment the definition statement runs. So they are read as
        loads of the scope being read.
        """
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self._read_definition_site(node.decorator_list, node.args, returns=node.returns)
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self._read_definition_site(node.decorator_list, node.args, returns=node.returns)
        return None

    def visit_Lambda(self, node: ast.Lambda) -> None:
        """A lambda's default values are read in the enclosing scope.

        The body is not descended into, because it has its own scope.
        The default values are not part of the body: they are
        evaluated where the lambda is written, so a name read there is
        a read of the enclosing scope.
        """
        self._read_definition_site((), node.args)
        return None

    def _read_definition_site(
        self,
        decorators: Sequence[ast.expr],
        arguments: ast.arguments | None,
        bases: Sequence[ast.expr] = (),
        keywords: Sequence[ast.keyword] = (),
        returns: ast.expr | None = None,
    ) -> None:
        """Read the expressions a definition statement evaluates.

        The decorators, the default values and the bases of a
        definition are evaluated in the scope that holds the
        definition, not in the scope the definition introduces. A name
        read there before the enclosing scope binds it is the same
        shape of error this check exists for, and it is a different
        shape from the one the binding forms cover, so it is read
        separately.

        An annotation is read here too, but only when the interpreter
        evaluates it when the definition runs. Whether it does depends
        on the interpreter and on the module, so the caller says which
        it is rather than this walk guessing.
        """
        for decorator in decorators:
            self.visit(decorator)
        if arguments is not None:
            for default in list(arguments.defaults) + [
                value for value in arguments.kw_defaults if value is not None
            ]:
                self.visit(default)
            if self.read_annotations:
                for argument in _all_arguments(arguments):
                    if argument.annotation is not None:
                        self.visit(argument.annotation)
        for base in bases:
            self.visit(base)
        for keyword in keywords:
            self.visit(keyword.value)
        if returns is not None and self.read_annotations:
            self.visit(returns)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        """A capture pattern binds its name in the enclosing function.

        `case name:` binds the name, `case Cls() as name:` binds it
        through the same node with the class pattern inside it, and the
        wildcard `case _:` binds nothing at all. A read of a captured
        name before the match statement is the same shape of error as a
        read before an assignment: the name is local to the function
        either way, so the earlier read is an UnboundLocalError rather
        than a lookup.

        The captured name is a plain string attribute of the pattern
        node, not a Name node, so a walk that only reads Name nodes
        never sees it. That is why this form has to be read explicitly.
        """
        if node.name:
            self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self.generic_visit(node)
        return None

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        """`case [*name]` binds the name in the enclosing function."""
        if node.name:
            self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self.generic_visit(node)
        return None

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        """`case {**name}` binds the name in the enclosing function."""
        if node.rest:
            self.events.append((node.lineno, node.col_offset, "bind", node.rest))
        self.generic_visit(node)
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """A nested class's name binds in the enclosing function.

        The class body is not descended into: that body has its own
        namespace, and a name bound in it is an attribute of the class,
        not a local of the enclosing function. The name of the class
        itself, though, is bound in the scope being read.

        The bases and the keyword arguments are not part of the body:
        they are evaluated in the scope that holds the class statement,
        at the moment that statement runs, so they are read as loads of
        the scope being read. The decorators are the same.
        """
        self.events.append((node.lineno, node.col_offset, "bind", node.name))
        self._read_definition_site(node.decorator_list, None, node.bases, node.keywords)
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

        An assignment expression is the one thing in a comprehension
        that does bind in the enclosing function. PEP 572 gives it the
        scope around the comprehension, so the name it binds is local
        to that function and a read of the name before the
        comprehension runs is an UnboundLocalError rather than a
        lookup. Its target is therefore read here as a binding of the
        enclosing function, and nothing else in the comprehension is.
        """
        generators = getattr(node, "generators", [])
        if generators:
            self.visit(generators[0].iter)
        for target in _assignment_targets(node):
            self.events.append((target.lineno, target.col_offset, "bind", target.id))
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


def _all_arguments(arguments: ast.arguments) -> list[ast.arg]:
    """Every argument a signature declares, in one list."""
    return (
        list(arguments.posonlyargs)
        + list(arguments.args)
        + list(arguments.kwonlyargs)
        + ([arguments.vararg] if arguments.vararg else [])
        + ([arguments.kwarg] if arguments.kwarg else [])
    )


def _module_defers_annotations(tree: ast.AST) -> bool:
    """Whether the module turns its annotations into strings.

    `from __future__ import annotations` makes every annotation a
    string, so the interpreter never evaluates one when the
    definition runs. The import has to be at the top of the module,
    where the interpreter requires it.
    """
    for statement in getattr(tree, "body", []):
        if not isinstance(statement, ast.ImportFrom):
            continue
        if statement.module != "__future__":
            continue
        for alias in statement.names:
            if alias.name == "annotations":
                return True
    return False


def _annotations_are_evaluated(tree: ast.AST) -> bool:
    """Whether an annotation is evaluated when the definition runs.

    Two things decide it, and both have to agree. Before Python 3.14
    an annotation is evaluated when the definition statement runs,
    unless the module defers it. From 3.14 on, PEP 649 makes the
    interpreter evaluate annotations lazily instead, so an annotation
    is no longer read at the definition at all.

    So the answer is asked of the interpreter rather than assumed, and
    a module that defers its annotations is excluded.
    """
    if sys.version_info >= (3, 14):
        return False
    return not _module_defers_annotations(tree)


def _all_functions(tree: ast.AST) -> list[ast.AST]:
    """Every function in a module, nested ones and methods included."""
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(node)
    return found


def _function_findings(
    func: ast.AST,
    module_names: set[str],
    read_annotations: bool = False,
) -> list[str]:
    """The names one function reads before it binds them."""
    walker = _ScopeWalker(read_annotations=read_annotations)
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
    read_annotations = _annotations_are_evaluated(tree)

    findings: list[str] = []
    for func in _all_functions(tree):
        findings.extend(_function_findings(func, module_names, read_annotations))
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


def test_a_match_capture_read_before_the_capture_is_caught() -> None:
    """Mutation proof: a capture pattern binds a local name.

    `case helper:` binds `helper` for the whole function, so reading it
    before the match statement is an UnboundLocalError. The captured
    name lives in a string attribute of the pattern node rather than
    in a Name node, so a walk that only reads Name nodes never sees
    this binding and the read goes unreported.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case helper:\n"
        "            pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before a match capture was not reported; findings were: %s"
        % findings
    )


def test_a_match_class_capture_read_before_the_capture_is_caught() -> None:
    """Mutation proof: `case Cls() as name` binds name locally too.

    The class pattern binds nothing itself; the `as name` part binds
    `name` in the function that holds the match, and it does so
    through the same pattern node that carries a plain capture.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case Holder() as helper:\n"
        "            pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before a match class capture was not reported; findings "
        "were: %s" % findings
    )


def test_a_match_star_capture_read_before_the_capture_is_caught() -> None:
    """Mutation proof: `case [*name]` binds name locally too.

    The starred capture names its bound name on the star node itself,
    so it is read from a different attribute than a plain capture.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case [first, *helper]:\n"
        "            pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before a match star capture was not reported; findings "
        "were: %s" % findings
    )


def test_a_match_mapping_rest_read_before_the_capture_is_caught() -> None:
    """Mutation proof: `case {**name}` binds name locally too.

    The rest capture names its bound name on the mapping node, under a
    third attribute name, and it binds in the enclosing function.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case {**helper}:\n"
        "            pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert any("helper" in finding for finding in findings), (
        "a read before a match mapping rest capture was not reported; "
        "findings were: %s" % findings
    )


def test_a_match_wildcard_binds_nothing() -> None:
    """Mutation proof: the wildcard pattern binds no name.

    `case _:` binds nothing at all, so a read of an unbound name next
    to it stays a plain lookup that fails with NameError. Treating the
    wildcard as a binding would report reads that are not errors.
    """
    source = (
        "def caller():\n"
        "    value = helper\n"
        "    match value:\n"
        "        case _:\n"
        "            pass\n"
        "    return value\n"
    )
    findings = shadowed_reads(source)
    assert not any("helper" in finding for finding in findings), (
        "the wildcard pattern was treated as a binding; findings were: %s"
        % findings
    )


def test_a_read_after_a_match_capture_is_not_reported() -> None:
    """Mutation proof: reading a capture after the match is not a finding.

    A capture binds the name for the whole function, so a read placed
    after the match statement is an ordinary local read and reporting
    it would make the check noisy enough to be ignored.
    """
    source = (
        "def caller():\n"
        "    match value:\n"
        "        case helper:\n"
        "            pass\n"
        "    return helper\n"
    )
    findings = shadowed_reads(source)
    assert not any("helper" in finding for finding in findings), (
        "a read after a match capture was reported; findings were: %s"
        % findings
    )


def _code_object(source: str, scope_name: str) -> "types.CodeType":
    """The code object of one function in a source, by name.

    The interpreter's own code object says which names are local to a
    function: `co_varnames` lists the names the function binds
    locally, and a name bound by a nested scope is absent from it. That
    is the authority this walk compares the check against, so the
    question of what a form binds is asked of the interpreter rather
    than answered by a second reading of the source.

    The source is compiled without inheriting the future statements of
    the code that calls `compile`. This module turns its own
    annotations into strings, and `compile` would hand that to the
    source it is given, so the interpreter would be answering about a
    source nobody wrote. A source that wants its annotations deferred
    says so itself, and that is the only deferral that counts.
    """
    namespace: dict[str, object] = {"items": ()}
    exec(compile(source, "<form>", "exec", dont_inherit=True), namespace)  # noqa: S102
    found = _find_code(namespace, scope_name)
    assert found is not None, "the source defines no function named %r" % scope_name
    return found


def _find_code(namespace: dict[str, object], scope_name: str) -> "types.CodeType | None":
    """Find one function's code object, at the top level or nested."""
    for value in namespace.values():
        if not isinstance(value, types.FunctionType):
            continue
        if value.__name__ == scope_name:
            return value.__code__
        for const in value.__code__.co_consts:
            if isinstance(const, types.CodeType) and const.co_name == scope_name:
                return const
    return None


def _runtime_raises_unbound_local(source: str, entry_name: str) -> bool:
    """Whether running the function raises UnboundLocalError.

    This is the error the whole check exists to predict, so the
    interpreter is asked directly whether it happens.

    The source is compiled without inheriting the future statements of
    the code that calls `compile`, for the reason given in
    `_code_object`: this module defers its own annotations, and the
    interpreter has to be answering about the source it was given.
    """
    namespace: dict[str, object] = {"items": ()}
    exec(compile(source, "<form>", "exec", dont_inherit=True), namespace)  # noqa: S102
    entry = namespace.get(entry_name)
    if not callable(entry):
        raise AssertionError("the source defines no callable named %r" % entry_name)
    try:
        entry()
    except UnboundLocalError:
        return True
    except Exception:
        return False
    return False


def _is_parameter(code: "types.CodeType", name: str) -> bool:
    """Whether the name is one of the scope's own parameters.

    A parameter is bound before the body runs, so there is no earlier
    read of it that could be wrong and no UnboundLocalError to see.
    This is the one place the scope's code object is asked about the
    name, because it is the one place the code object and the
    interpreter agree on every version: a parameter is listed there,
    whatever else the version does with the names a comprehension
    binds.
    """
    argument_count = code.co_argcount + code.co_kwonlyargcount
    return name in code.co_varnames[:argument_count]


def test_every_binding_form_the_check_reads_is_the_way_the_interpreter_binds_it() -> None:
    """The whole list of forms is walked, and the check agrees with it.

    The docstring lists the forms a binding can take. This walks that
    list and asks the interpreter what each one does, then asks the
    check the same question, so the two must agree.

    A form the check does not read is a form whose read goes
    unreported, and that is the whole class of break this file exists
    to catch: the check reads some of the forms and is silent about the
    rest, so the ones it is silent about are the ones nobody looks at.

    Two questions are asked of each form, and they are different
    questions. Whether the form makes the name local is asked of the
    interpreter's code object. Whether reading the name before the
    binding is an error is asked by running the function, because that
    is the error the check predicts. A form can make a name local
    without producing that error, and the parameter is one of them:
    the name is bound before the body runs, so there is no earlier
    read to be wrong.
    """
    disagreements: list[str] = []
    walked: list[str] = []

    for form, source, scope, entry, name, local, min_version in BINDING_FORMS:
        if sys.version_info < min_version:
            continue
        walked.append(form)

        code = _code_object(source, scope)
        raises = _runtime_raises_unbound_local(source, entry)

        # Whether the form makes the name local is asked of the
        # interpreter by running it, not by reading the code object.
        # The code object's answer is version-dependent for the forms
        # that involve a comprehension: from 3.12 a list comprehension
        # is inlined and its iteration variable is listed among the
        # enclosing scope's local names, and before 3.12 an
        # assignment expression inside a comprehension binds the
        # enclosing scope through a cell rather than through a local
        # name. The interpreter does not behave that way either way --
        # a read of that name before the comprehension runs is an
        # UnboundLocalError on 3.10 and on 3.14 alike -- so the code
        # object cannot be asked, and the interpreter is asked by
        # running it instead.
        #
        # A parameter is the one form that makes a name local without
        # an earlier read being able to be wrong: it is bound before
        # the body runs. The scope's own code object is asked about
        # that one, because there the code object and the interpreter
        # agree on every version.
        if _is_parameter(code, name):
            interpreter_local = True
        else:
            interpreter_local = raises
        if interpreter_local != local:
            disagreements.append(
                "%s: the interpreter says the name is %s local to %s, "
                "the docstring says it %s"
                % (
                    form,
                    "" if interpreter_local else "not",
                    scope,
                    "" if local else "not",
                )
            )

        findings = shadowed_reads(source)
        reported = any(name in finding for finding in findings)

        if raises and not reported:
            disagreements.append(
                "%s: the interpreter raises UnboundLocalError, the check reported "
                "nothing; findings were: %s" % (form, findings)
            )
        if not raises and reported:
            disagreements.append(
                "%s: the interpreter does not raise UnboundLocalError, the check "
                "reported it anyway; findings were: %s" % (form, findings)
            )

    assert walked, (
        "no binding form was walked, so this check is proving nothing; the "
        "interpreter is %s" % ".".join(str(part) for part in sys.version_info[:2])
    )
    assert not disagreements, (
        "the check and the interpreter disagree about a binding form:\n"
        + "\n".join(disagreements)
    )


def test_every_read_site_the_check_reads_is_the_way_the_interpreter_reads_it() -> None:
    """The whole list of read sites is walked, and the check agrees with it.

    The docstring lists the sites where a definition statement reads a
    name. This walks that list and asks the interpreter what each one
    does, then asks the check the same question, so the two must
    agree.

    A site the check does not read is a site whose read goes
    unreported, and that is the same class of break the binding forms
    are walked for: the check reads some of the sites and is silent
    about the rest, so the ones it is silent about are the ones nobody
    looks at.

    The question asked of the interpreter is the one that matters here:
    whether reading the name at that site, before the enclosing scope
    binds it, raises UnboundLocalError. That is the error the check
    predicts, so the interpreter is asked directly whether it happens.

    A site the interpreter does not read this way is skipped rather
    than failing the walk: an annotation is read when the definition
    runs before 3.14 and not at all from 3.14 on, and the check asks
    the interpreter which of the two it is, per module.
    """
    disagreements: list[str] = []
    walked: list[str] = []

    for site, source, scope, entry, name, min_version in READ_SITES:
        if sys.version_info < min_version:
            continue

        code = _code_object(source, scope)
        interpreter_local = name in code.co_varnames
        if not interpreter_local:
            # The name is not local to the scope, so reading it there
            # is an ordinary lookup and not the error this check
            # predicts. The site is not a read site on this
            # interpreter.
            continue
        walked.append(site)

        findings = shadowed_reads(source)
        reported = any(name in finding for finding in findings)
        raises = _runtime_raises_unbound_local(source, entry)

        if raises and not reported:
            disagreements.append(
                "%s: the interpreter raises UnboundLocalError, the check reported "
                "nothing; findings were: %s" % (site, findings)
            )
        if not raises and reported:
            disagreements.append(
                "%s: the interpreter does not raise UnboundLocalError, the check "
                "reported it anyway; findings were: %s" % (site, findings)
            )

    assert walked, (
        "no read site was walked, so this check is proving nothing; the "
        "interpreter is %s" % ".".join(str(part) for part in sys.version_info[:2])
    )
    assert not disagreements, (
        "the check and the interpreter disagree about a read site:\n"
        + "\n".join(disagreements)
    )


def test_a_read_site_the_check_does_not_read_is_reported_by_the_walk() -> None:
    """Negative control: the walk over the read sites can complain.

    The walk above only means something if it can complain. This holds
    a comparison that reports no finding at all against the same
    source the real check reads, so a rule that had been quietly
    emptied out would turn this red rather than leaving the suite
    green.
    """
    source = (
        "def caller():\n"
        "    @helper\n"
        "    def inner():\n"
        "        pass\n"
        "    helper = 1\n"
        "    return inner\n"
    )

    def never_complains(_source: str) -> list[str]:
        return []

    assert not never_complains(source), (
        "the negative control returned a finding, so it is not the control it "
        "claims to be"
    )
    assert shadowed_reads(source), (
        "the real check did not find the read at the definition site, so the "
        "control proves nothing about it"
    )
