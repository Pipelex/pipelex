"""The operands of a formula, compared with those openpyxl's tokenizer finds."""

import random

import pytest
from openpyxl.formula.tokenizer import Tokenizer

from pipelex.tools.tabular.exceptions import UnreadableFormulaError
from pipelex.tools.tabular.formula_operands import operand_spans

FORMULAS = [
    "=SUM(B2:B4)",
    "=SUBTOTAL(109,$C$4:$C$5)",
    "=B5+5",
    "=-B5*1.2%",
    "=1E+5+B2",
    "=1.5e-3*C7",
    "=LOG10(A1)&A10",
    "= SUM( B2:B4 , C2 ) \n+ 1",
    "='Rates, 2026'!$A$1*B2",
    "='It''s here'!A1:B2",
    "=Rates!A1+Rates!Total",
    "=[1]Rates!A1",
    "='[Budget 2026.xlsx]Rates'!A1",
    '="Total ""net"" B2: "&B2',
    '=IF(A3="","",B3*C3)',
    "=SUM(Lines[[#This Row],[Net amount]:[Tax (20%)]])+B2",
    "=Lines[Amount]*2",
    "=IF(ISNA(#N/A),#REF!+B2,Rates!#REF!)",
    "={1,2;3,4}*A1",
    '=INDEX((A1:B2,D1:E2),1,1,2)<>"x"',
    "=A1:INDEX(B:B,3)",
    "=(A1 B1)",
    "=TRUE",
    "=A:A",
    "=3:5",
    "=_xlfn.XLOOKUP(B2,A:A,C:C)",
    "=été!A1+B2",
    "=",
]


def _operands(formula: str) -> list[str]:
    return [formula[start:end] for start, end in operand_spans(formula=formula)]


def _references_of_the_tokenizer(formula: str) -> list[str]:
    return [token.value for token in Tokenizer(formula).items if token.type == "OPERAND" and token.subtype == "RANGE"]


def _is_reference(operand: str) -> bool:
    """Whether openpyxl's tokenizer types the operand as a reference or a name, rather than as a number or a boolean."""
    if operand in {"TRUE", "FALSE"} or operand[-1:] in {"E", "e"}:
        return False
    try:
        float(operand)
    except ValueError:
        return True
    return False


class TestFormulaOperands:
    @pytest.mark.parametrize("formula", FORMULAS)
    def test_the_references_of_a_formula_are_those_the_tokenizer_finds(self, formula: str) -> None:
        assert [operand for operand in _operands(formula) if _is_reference(operand)] == _references_of_the_tokenizer(formula)

    def test_the_references_of_composed_formulas_are_those_the_tokenizer_finds(self) -> None:
        generator = random.Random(2026)
        operands = ["B2", "$C$4:$C$5", "'My sheet'!A1", "Lines[[#This Row],[Net]]", '"a, ""b"" (c)"', "12.5", "Rates!A1:B2", "#N/A", "TRUE", "total"]
        operators = ["+", "-", "*", "/", "^", "&", "=", "<>", ">=", " , ", " "]
        for _ in range(300):
            parts = ["="]
            for _ in range(generator.randint(1, 8)):
                operand = generator.choice(operands)
                parts.append(generator.choice([operand, f"SUM({operand},{generator.choice(operands)})", f"({operand})"]))
                parts.append(generator.choice(operators))
            formula = "".join([*parts, "B9"])
            assert [operand for operand in _operands(formula) if _is_reference(operand)] == _references_of_the_tokenizer(formula), formula

    @pytest.mark.parametrize("formula", ['=B2&"open', "='open!A1", "=Lines[[Net]", "=B2+#WRONG!"])
    def test_a_formula_no_spreadsheet_writes_is_refused(self, formula: str) -> None:
        with pytest.raises(UnreadableFormulaError):
            _operands(formula)
