"""Spreadsheet-safe CSV output."""
import csv
import re

TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")


def safe_cell(value):
    """
    >>> safe_cell('=HYPERLINK("http://x")'), safe_cell("-3"), safe_cell(-3), safe_cell("Ann"), safe_cell(None)
    ('\\'=HYPERLINK("http://x")', '-3', -3, 'Ann', None)
    >>> safe_cell("+1 416 555 0100"), safe_cell("\\t=1+1")
    ("'+1 416 555 0100", "'\\t=1+1")
    """
    if isinstance(value, str) and value.startswith(TRIGGERS) and not _NUMBER.match(value):
        return "'" + value
    return value


class SafeDictWriter(csv.DictWriter):
    def writerow(self, rowdict):
        return super().writerow({k: safe_cell(v) for k, v in rowdict.items()})

    def writerows(self, rowdicts):
        for rowdict in rowdicts:
            self.writerow(rowdict)
