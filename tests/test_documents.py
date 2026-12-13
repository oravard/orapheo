"""Documents read and corrected from their files (documents.py, mcp_servers/documents.py)."""

import asyncio
import zipfile

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol import documents
from aivoicecontrol.desktop.atspi import AppWindow, Node
from aivoicecontrol.desktop.wayland import ACTIVATED, Window
from aivoicecontrol.documents import Correction, corrected_name, paragraphs_of, write_corrected_copy
from aivoicecontrol.mcp_servers import documents as server
from aivoicecontrol.userdirs import display_path

ODT_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'office:version="1.3"><office:body><office:text>'
    '<text:h text:outline-level="1">La sortie a était bien</text:h>'
    '<text:p text:style-name="P1">Les élèves ont été très '
    '<text:span text:style-name="T1">intéressé</text:span> '
    'par la visite &amp; le musée.<text:note text:id="n1"><text:note-citation>1</text:note-citation>'
    "<text:note-body><text:p>Une note.</text:p></text:note-body></text:note></text:p>"
    '<text:p>Deux<text:s text:c="2"/>espaces et<text:tab/>tabulation.</text:p>'
    "<text:p>Il dit <text:span>« bonjour »</text:span> l’autre jour"
    "<office:annotation><dc:creator>Moi</dc:creator><text:p>commentaire</text:p></office:annotation>.</text:p>"
    "<text:p/>"
    "<text:p>Le même mot, le même mot.</text:p>"
    "</office:text></office:body></office:document-content>"
)

DOCX_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:document xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14"><w:body>'
    "<w:p><w:r><w:t>Les élèves ont été très </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>intéressé</w:t></w:r>"
    '<w:r><w:t xml:space="preserve"> par la visite.</w:t></w:r></w:p>'
    "<w:p><w:r><w:t>Fin</w:t></w:r><w:r><w:tab/><w:t>x</w:t></w:r>"
    "<w:del><w:r><w:delText>supprimé</w:delText></w:r></w:del></w:p>"
    "</w:body></w:document>"
)


def make_zip(path, member, xml):
    with zipfile.ZipFile(path, "w") as z:
        if path.suffix == ".odt":
            z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr(member, xml.encode())
        z.writestr("styles.xml", "<styles/>")
    return path


@pytest.fixture
def odt(tmp_path):
    return make_zip(tmp_path / "Compte rendu.odt", "content.xml", ODT_XML)


def content(path, member="content.xml"):
    return zipfile.ZipFile(path).read(member).decode()


def test_paragraphs_of_an_odt(odt):
    assert paragraphs_of(odt) == [
        "La sortie a était bien",
        "Les élèves ont été très intéressé par la visite & le musée.",  # the note's number left out
        "Une note.",  # a note: a paragraph of its own
        "Deux  espaces et\ttabulation.",
        "Il dit « bonjour » l’autre jour.",  # the comment left out
        "Le même mot, le même mot.",  # the empty paragraph is not numbered
    ]


def test_corrected_copy_keeps_the_formatting(odt):
    copy, outcome = write_corrected_copy(odt, [
        Correction("la sortie a était", "la sortie a été"),  # case of the document kept around it
        Correction("très intéressé par", "très intéressés par"),
        Correction("par la visite", "par la <grande> visite"),
        Correction("l'autre jour", "l'autre soir"),  # typed apostrophe, typographic in the text
        Correction("« bonjour »", "« Bonjour »"),  # plain spaces typed, non-breaking in the text
        Correction("Deux  espaces", "Deux espaces"),  # crosses <text:s>: refused
        Correction("même mot", "mot même"),  # twice: refused…
        Correction("Le même mot, le même", "Le même mot, le", paragraph=6),
        Correction("introuvable", "x"),
        Correction("il dit", "Il disait"),  # whatever the case: « Il » kept
    ])  # fmt: skip
    assert copy == odt.with_name("Compte rendu (corrigé).odt")
    assert content(odt) == ODT_XML  # the original is untouched
    assert paragraphs_of(copy) == [
        "La sortie a été bien",
        "Les élèves ont été très intéressés par la <grande> visite & le musée.",
        "Une note.",
        "Deux  espaces et\ttabulation.",
        "Il disait « Bonjour » l’autre soir.",
        "Le même mot, le mot.",
    ]
    xml = content(copy)
    assert '<text:span text:style-name="T1">intéressés</text:span>' in xml  # still bold
    assert "la &lt;grande&gt; visite &amp; le musée" in xml
    assert "<text:note-citation>1</text:note-citation>" in xml and "<dc:creator>Moi</dc:creator>" in xml
    assert (
        xml.startswith('<?xml version="1.0" encoding="UTF-8"?><office:document-content')
        and 'office:version="1.3"' in xml
    )
    assert ("Le même mot, le même", 1) in [(c.find, n) for c, n in outcome.done]
    failed = {c.find: why for c, why in outcome.failed}
    assert "tabulation" in failed["Deux  espaces"]
    assert failed["même mot"].startswith("2 endroits (paragraphes 6)")
    assert failed["introuvable"].startswith("introuvable")
    with zipfile.ZipFile(copy) as z:  # still a valid OpenDocument: « mimetype » first, stored
        first = z.infolist()[0]
        assert (first.filename, first.compress_type) == ("mimetype", zipfile.ZIP_STORED)
        assert z.read("styles.xml") == b"<styles/>"


def test_a_case_correction_is_made(odt):
    copy, _ = write_corrected_copy(odt, [Correction("le musée", "le Musée")])
    assert "la visite & le Musée." in paragraphs_of(copy)[1]


def test_repeated_mistake_corrected_everywhere_when_asked(odt):
    copy, outcome = write_corrected_copy(odt, [Correction("même mot", "seul mot", all=True)])
    assert outcome.done[0][1] == 2
    assert paragraphs_of(copy)[-1] == "Le seul mot, le seul mot."


def test_no_copy_without_any_correction(odt):
    copy, outcome = write_corrected_copy(odt, [Correction("rien de tel", "x")])
    assert copy is None and len(outcome.failed) == 1
    assert not odt.with_name("Compte rendu (corrigé).odt").exists()


def test_corrected_copy_of_a_word_document(tmp_path):
    docx = make_zip(tmp_path / "lettre.docx", "word/document.xml", DOCX_XML)
    assert paragraphs_of(docx) == [
        "Les élèves ont été très intéressé par la visite.",
        "Fin\tx",
    ]  # no deleted text
    copy, _ = write_corrected_copy(docx, [
        Correction("très intéressé par", "très intéressés par"),
        Correction("Fin", " Fin "),  # spaces at the ends of a <w:t>: kept only with xml:space
    ])  # fmt: skip
    xml = content(copy, "word/document.xml")
    assert "<w:rPr><w:b/></w:rPr><w:t>intéressés</w:t>" in xml
    assert '<w:t xml:space="preserve"> Fin </w:t>' in xml
    assert 'mc:Ignorable="w14"' in xml and "<w:delText>supprimé</w:delText>" in xml  # all the rest as it was
    assert copy.name == "lettre (corrigé).docx"


def test_plain_text_copy(tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("Premiere ligne\n\nDeuxième ligne a corriger\n", encoding="utf-8")
    copy, _ = write_corrected_copy(
        notes, [Correction("Premiere", "Première"), Correction("a corriger", "à corriger")]
    )
    assert copy.read_text(encoding="utf-8") == "Première ligne\n\nDeuxième ligne à corriger\n"
    assert notes.read_text(encoding="utf-8").startswith("Premiere")


def test_names_of_the_copies(tmp_path):
    doc = tmp_path / "x.odt"
    assert corrected_name(doc) == tmp_path / "x (corrigé).odt"
    (tmp_path / "x (corrigé).odt").touch()
    assert corrected_name(doc) == tmp_path / "x (corrigé 2).odt"
    assert (
        corrected_name(tmp_path / "x (corrigé).odt") == tmp_path / "x (corrigé 2).odt"
    )  # not « (corrigé) (corrigé) »
    assert documents.free_name(tmp_path, "x", ".pdf") == tmp_path / "x.pdf"


def test_unsupported_and_damaged_files(tmp_path):
    (tmp_path / "photo.png").write_bytes(b"x")
    with pytest.raises(documents.DocumentError, match="format non pris en charge"):
        paragraphs_of(tmp_path / "photo.png")
    (tmp_path / "faux.odt").write_text("pas un zip", encoding="utf-8")
    with pytest.raises(documents.DocumentError, match="abîmé"):
        paragraphs_of(tmp_path / "faux.odt")


# --- the tool server ------------------------------------------------------------------------


@pytest.fixture
def no_window(monkeypatch):
    async def none(path, paragraphs):
        return None

    monkeypatch.setattr(server, "unsaved_changes", none)


def test_read_document_numbers_the_paragraphs(odt, no_window, monkeypatch):
    out = asyncio.run(server.read_document(str(odt)))
    assert out.splitlines()[0] == f"Document « {display_path(odt)} » (6 paragraphes) :"
    assert out.splitlines()[1:3] == [
        "[1] La sortie a était bien",
        "[2] Les élèves ont été très intéressé par la visite & le musée.",
    ]
    assert out.endswith("(fin du document)")
    monkeypatch.setattr(server, "PART_CHARS", 60)
    first = asyncio.run(server.read_document(str(odt)))
    assert "partie 1/" in first and first.endswith("(suite : part=2)")
    with pytest.raises(ToolError, match="n'a que"):
        asyncio.run(server.read_document(str(odt), part=9))


def test_documents_found_by_their_name(odt, no_window, monkeypatch):
    monkeypatch.setattr(server.Path, "home", lambda: odt.parent)
    assert "La sortie" in asyncio.run(server.read_document("Compte rendu.odt"))  # the window's title
    with pytest.raises(ToolError, match="introuvable"):
        asyncio.run(server.read_document("autre.odt"))


def test_save_corrected_copy_tool(odt, no_window):
    out = asyncio.run(server.save_corrected_copy(str(odt), [
        server.CorrectionItem(find="a était", replace="a été"),
        server.CorrectionItem(find="absent", replace="x"),
    ]))  # fmt: skip
    assert out.startswith(
        f"Copie corrigée enregistrée : {display_path(odt.with_name('Compte rendu (corrigé).odt'))} "
        "(1 correction(s) ;"
    )
    assert "Non faites (1) :\n- « absent » : introuvable" in out
    with pytest.raises(ToolError, match="aucune correction faite"):
        asyncio.run(server.save_corrected_copy(str(odt), [server.CorrectionItem(find="absent", replace="x")]))


def test_unsaved_changes_are_seen_in_the_window(odt, monkeypatch):
    """The window shows a paragraph the file does not have: the work is not saved."""
    from aivoicecontrol.mcp_servers import desktop

    monkeypatch.setattr(server, "WINDOWS", False)  # the accessibility tree (Windows: titles only)

    window = Window("w", "Compte rendu.odt — LibreOffice Writer", "libreoffice-writer", {ACTIVATED})
    shown = ["• La sortie a était bien", "Une phrase ajoutée sans enregistrer."]

    class FakeA11y:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def windows(self):
            return [AppWindow("soffice", window.title, ("bus", "/w"), True)]

        async def tree(self, ref):
            doc = Node(("bus", "/d"), role="document text", in_document=True)
            doc.children = [
                Node(("bus", f"/{i}"), role="paragraph", text=t, in_document=True)
                for i, t in enumerate(shown)
            ]
            return Node(("bus", "/w"), role="frame", children=[doc])

    monkeypatch.setattr(desktop, "_compositor_windows", lambda: [window])
    monkeypatch.setattr("aivoicecontrol.desktop.atspi.Accessibility", FakeA11y)
    paragraphs = paragraphs_of(odt)
    seen = asyncio.run(server.unsaved_changes(odt, paragraphs))
    assert seen.startswith(
        "ATTENTION : le document ouvert dans « Compte rendu.odt — LibreOffice Writer » "
        "(par exemple : « Une phrase ajoutée sans enregistrer. ») a des changements non enregistrés"
    )
    with pytest.raises(ToolError, match="changements non enregistrés"):
        asyncio.run(
            server.save_corrected_copy(str(odt), [server.CorrectionItem(find="a était", replace="a été")])
        )
    shown.pop()  # saved: the window and the file agree (a list mark « • » is not text)
    assert asyncio.run(server.unsaved_changes(odt, paragraphs)) is None
    # LibreOffice closed without saving: it offers to recover this document
    window.title, window.app_id = "Récupération de document LibreOffice 26.2", "soffice"
    shown[:] = ["Compte rendu", "Tout abandonner"]
    seen = asyncio.run(server.unsaved_changes(odt, paragraphs))
    assert seen.startswith(
        "ATTENTION : LibreOffice propose de récupérer une version non enregistrée de ce document"
    )
    shown[:] = ["Autre document", "Tout abandonner"]  # another document to recover: not this one
    assert asyncio.run(server.unsaved_changes(odt, paragraphs)) is None
