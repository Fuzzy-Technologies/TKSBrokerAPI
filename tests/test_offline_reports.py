"""Check the DOM of archived SDK reports without JavaScript, a server or companion files."""

from xml.etree import ElementTree

from mako.template import Template

from tksbrokerapi.Templates import COMMON_CSS, MAIN_INFO_TEMPLATE
from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer


def test_ArchivedReport(tmp_path):
    """Move just the SDK export and verify headings, totals and visible instrument cells."""

    client = object.__new__(TinkoffBrokerServer)
    client.instrumentsFile = str(tmp_path / "instruments.md")
    client.useHTMLReports = True
    client.iList = {
        "Bonds": {
            "TEST": {
                "ticker": "TEST", "name": r"ОФЗ & Банк \| `26207`", "figi": "TEST-FIGI",
                "currency": "rub", "lot": 1, "step": 0.01,
            }
        },
        "Shares": {},
    }
    markdown = client.ShowInstrumentsInfo(show=False, onlyFiles=True)
    assert r"ОФЗ & Банк \| `26207`" in markdown, "The original Markdown changed"

    archive = tmp_path / "archive"
    archive.mkdir()
    path = (tmp_path / "instruments.html").rename(archive / "report.html")
    document = ElementTree.parse(path)
    body = document.find("body/main")

    assert document.findtext("head/title") == "List of instruments", "Incorrect title"
    assert body is not None and body.findtext("h1", "").startswith("All available instruments"), "Missing visible heading"
    assert [node.text for node in body.findall("h2")] == [
        "Bonds available. Total: [1]", "Shares available. Total: [0]",
    ], "Incorrect totals"
    assert body.findtext("table/thead/tr/th") == "Ticker", "Missing column headings"
    assert body.findtext("table/tbody/tr/td/code") == "26207", "Inline code did not survive export"
    rows = [["".join(cell.itertext()) for cell in row] for row in body.findall("table/tbody/tr")]
    assert rows == [["TEST", "ОФЗ & Банк | 26207", "TEST-FIGI", "rub", "1", "0.01"]], "Incorrect archived cells"

    styles = document.findtext("head/style", "").lower()
    assert styles and "url(" not in styles and "@import" not in styles, "External stylesheet dependency"
    assert not any(node.tag == "script" or {"src", "href"} & node.attrib.keys() for node in document.iter()), "External asset"


def test_InertReportValues():
    """Never interpret report text as HTML, JavaScript or template source."""

    title = '</title><script src="https://invalid.example/script.js"></script>'
    value = '<img src="https://invalid.example/image"/> ${1+2} </script> & [link](https://invalid.example/)'
    report = Template(text=MAIN_INFO_TEMPLATE).render(mainTitle=title, commonCSS=COMMON_CSS, markdown=value)
    document = ElementTree.fromstring(report)

    assert document.findtext("head/title") == title, "Title markup was evaluated"
    assert document.findtext("body/main/p") == value, "Report data was evaluated"
    assert not document.findall(".//script") and not document.findall(".//img"), "Active content escaped the report"
