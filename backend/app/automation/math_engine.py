"""
JARVIS Universal Mathematical Engine
Evaluates any mathematical expression accurately:
Addition, subtraction, multiplication, division, percentages, decimals,
square roots, powers, and complex algebraic expressions with parentheses.
Safe AST evaluation with zero security risks.
"""

from . import desktop_init
import ast
import math
import re
import operator
import logging
from typing import Dict, Any, Optional, Tuple

logger = logging.getLogger("jarvis.math")

# Supported operators for safe AST evaluation
SAFE_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

# Safe math functions
SAFE_FUNCTIONS = {
    "sqrt": math.sqrt,
    "root": math.sqrt,
    "pow": math.pow,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log10,
    "ln": math.log,
    "pi": math.pi,
    "e": math.e,
}

class MathEngine:
    def __init__(self):
        pass

    def parse_natural_query(self, text: str) -> Optional[str]:
        """
        Translates conversational math phrases into standard algebraic expressions.
        e.g.:
        - "what is 250 plus 45" -> "250 + 45"
        - "square root of 144" -> "sqrt(144)"
        - "2 to the power of 8" -> "2 ** 8"
        - "5 power 3" -> "5 ** 3"
        - "4 squared" -> "4 ** 2"
        - "2 cubed" -> "2 ** 3"
        - "25 percent of 800" -> "(800 * 25) / 100"
        - "12.5 multiplied by 4.2" -> "12.5 * 4.2"
        - "1500 divided by 30" -> "1500 / 30"
        """
        t = text.lower().strip()

        # Remove filler words and articles
        t = re.sub(
            r"\b(calculate|what is|compute|solve|how much is|can you calculate|please|jarvis|value of|the answer for|the|a|an)\b",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"\b(in calculator|using calculator|on calculator|inside calculator)\b", "", t, flags=re.IGNORECASE).strip()

        # 1. Percentage patterns:
        # "X percent of Y" or "X% of Y" -> "(Y * X) / 100"
        pct_of = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(\d+(?:\.\d+)?)", t)
        if pct_of:
            pct_val = pct_of.group(1)
            base_val = pct_of.group(2)
            t = t.replace(pct_of.group(0), f"({base_val} * {pct_val}) / 100")

        # "Y plus X%" or "Y + X percent" -> "Y + (Y * X / 100)"
        pct_add = re.search(r"(\d+(?:\.\d+)?)\s*(?:\+|\bplus\b)\s*(\d+(?:\.\d+)?)\s*(?:%|percent)", t)
        if pct_add:
            base_val = pct_add.group(1)
            pct_val = pct_add.group(2)
            t = t.replace(pct_add.group(0), f"({base_val} + ({base_val} * {pct_val} / 100))")

        # "Y minus X%" or "Y - X percent" -> "Y - (Y * X / 100)"
        pct_sub = re.search(r"(\d+(?:\.\d+)?)\s*(?:\-|\bminus\b)\s*(\d+(?:\.\d+)?)\s*(?:%|percent)", t)
        if pct_sub:
            base_val = pct_sub.group(1)
            pct_val = pct_sub.group(2)
            t = t.replace(pct_sub.group(0), f"({base_val} - ({base_val} * {pct_val} / 100))")

        # 2. Square root patterns:
        # "square root of X" or "sqrt of X" or "root of X" -> "sqrt(X)"
        sqrt_match = re.search(r"(?:square\s+root|sqrt|root)\s+of\s+(\d+(?:\.\d+)?)", t)
        if sqrt_match:
            val = sqrt_match.group(1)
            t = t.replace(sqrt_match.group(0), f"sqrt({val})")
        else:
            sqrt_match2 = re.search(r"(?:square\s+root|sqrt)\s+(\d+(?:\.\d+)?)", t)
            if sqrt_match2:
                val = sqrt_match2.group(1)
                t = t.replace(sqrt_match2.group(0), f"sqrt({val})")

        # 3. Power / Exponent patterns:
        # "X to the power of Y" / "X to power Y" / "X power Y" -> "X ** Y"
        pow_match1 = re.search(r"(\d+(?:\.\d+)?)\s*(?:(?:to\s+)?(?:the\s+)?power\s+(?:of\s+)?)\s*(\d+(?:\.\d+)?)", t)
        if pow_match1:
            base = pow_match1.group(1)
            exp = pow_match1.group(2)
            t = t.replace(pow_match1.group(0), f"{base} ** {exp}")

        # "X squared" -> "X ** 2"
        t = re.sub(r"(\d+(?:\.\d+)?)\s*squared", r"\1 ** 2", t)
        # "X cubed" -> "X ** 3"
        t = re.sub(r"(\d+(?:\.\d+)?)\s*cubed", r"\1 ** 3", t)
        # "X ^ Y" -> "X ** Y"
        t = re.sub(r"\^", " ** ", t)

        # 4. Verbal operator replacements:
        t = re.sub(r"\b(multiplied\s+by|times|into)\b", "*", t)
        t = re.sub(r"\b(divided\s+by|over)\b", "/", t)
        t = re.sub(r"\b(plus|add(?:ed\s+to)?)\b", "+", t)
        t = re.sub(r"\b(minus|subtracted\s+from|less)\b", "-", t)
        # Replace standalone 'x' as multiplication if between numbers
        t = re.sub(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", r"\1 * \2", t)

        # Check if there are digits
        if not re.search(r"\d", t):
            return None

        # Sanitize allowed characters
        allowed_chars = set("0123456789.+-*/()%* sqrtpowabsround sincostanloglnpie,")
        if not all(c in allowed_chars for c in t):
            return None

        return t.strip()

    def evaluate_ast(self, expr_str: str) -> float:
        """
        Safely evaluates an algebraic expression via Python's AST module.
        """
        parsed = ast.parse(expr_str, mode="eval")

        def _eval_node(node):
            if isinstance(node, ast.Expression):
                return _eval_node(node.body)
            elif isinstance(node, ast.Constant):  # Python 3.8+ numbers
                return node.value
            elif isinstance(node, ast.Num):  # Python compat
                return node.n
            elif isinstance(node, ast.BinOp):
                op_type = type(node.op)
                if op_type in SAFE_OPERATORS:
                    left = _eval_node(node.left)
                    right = _eval_node(node.right)
                    return SAFE_OPERATORS[op_type](left, right)
                raise ValueError(f"Unsupported operator: {op_type}")
            elif isinstance(node, ast.UnaryOp):
                op_type = type(node.op)
                if op_type in SAFE_OPERATORS:
                    operand = _eval_node(node.operand)
                    return SAFE_OPERATORS[op_type](operand)
                raise ValueError(f"Unsupported unary operator: {op_type}")
            elif isinstance(node, ast.Call):
                func_name = getattr(node.func, "id", None)
                if func_name in SAFE_FUNCTIONS:
                    args = [_eval_node(a) for a in node.args]
                    return SAFE_FUNCTIONS[func_name](*args)
                raise ValueError(f"Unsupported function call: {func_name}")
            elif isinstance(node, ast.Name):
                if node.id in SAFE_FUNCTIONS:
                    return SAFE_FUNCTIONS[node.id]
                raise ValueError(f"Unsupported variable name: {node.id}")
            else:
                raise ValueError(f"Unsupported AST node: {type(node)}")

        return _eval_node(parsed)

    def calculate(self, text: str) -> Dict[str, Any]:
        """
        Full evaluation pipeline: parses natural query, computes result safely,
        formats response, and returns execution dictionary.
        """
        parsed_expr = self.parse_natural_query(text)
        if not parsed_expr:
            return {
                "success": False,
                "error": f"Could not interpret a valid mathematical expression from '{text}'."
            }

        try:
            val = self.evaluate_ast(parsed_expr)

            # Format integer vs float cleanly
            if isinstance(val, (int, float)):
                if abs(val - round(val)) < 1e-9:
                    clean_res = f"{int(round(val)):,}"
                else:
                    # Round decimals to up to 4 places
                    clean_res = f"{round(val, 4):,}"
            else:
                clean_res = str(val)

            # Format display expression
            clean_display_expr = (
                parsed_expr.replace("**", "^")
                .replace(" * ", " × ")
                .replace(" / ", " ÷ ")
            )

            speech = f"The result is {clean_res}, sir."

            return {
                "success": True,
                "expression": clean_display_expr,
                "raw_expression": parsed_expr,
                "result": clean_res,
                "speech_response": speech,
            }
        except ZeroDivisionError:
            return {
                "success": False,
                "error": "Division by zero is undefined.",
                "speech_response": "Division by zero is undefined, sir."
            }
        except Exception as e:
            logger.error(f"Evaluation error for '{parsed_expr}': {e}")
            return {
                "success": False,
                "error": str(e),
                "speech_response": f"I was unable to calculate that expression due to an error: {str(e)}"
            }

math_engine = MathEngine()
