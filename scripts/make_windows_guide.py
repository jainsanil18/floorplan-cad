"""Write docs/Floorplan-CAD-Windows-guide.pdf: how to use the Windows app with Claude.

    uv run --with reportlab python scripts/make_windows_guide.py [screenshots folder]

The screenshots folder holds 1-files-w.png, 2-rules-w.png, 3-materials-w.png and 4-viewer-w.png (the app at 1440x900).
"""
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

ROOT = Path(__file__).resolve().parent.parent
VERSION = next(line.split('"')[1] for line in (ROOT / "floorplan/app.py").read_text().splitlines()
               if line.startswith("VERSION = "))
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "guide-shots"
OUT = ROOT / "docs" / "Floorplan-CAD-Windows-guide.pdf"

ACC = colors.HexColor("#E8501E")
INK = colors.HexColor("#1D1A18")
MUTE = colors.HexColor("#6B625C")
LINE = colors.HexColor("#E4DDD7")
SOFT = colors.HexColor("#FBF6F2")

body = ParagraphStyle("body", fontName="Helvetica", fontSize=10.5, leading=15, textColor=INK, spaceAfter=6)
small = ParagraphStyle("small", parent=body, fontSize=9, leading=12.5, textColor=MUTE)
cell = ParagraphStyle("cell", parent=body, fontSize=9.5, leading=13, spaceAfter=0)
cellb = ParagraphStyle("cellb", parent=cell, fontName="Helvetica-Bold")
h1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=17, leading=22, textColor=INK, spaceBefore=6,
                    spaceAfter=8)
h2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12, leading=16, textColor=INK, spaceBefore=8,
                    spaceAfter=4)
title = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=30, leading=36, textColor=INK, alignment=TA_LEFT)
sub = ParagraphStyle("sub", fontName="Helvetica", fontSize=14, leading=20, textColor=MUTE)
num = ParagraphStyle("num", parent=body, fontName="Helvetica-Bold", textColor=ACC, spaceAfter=0)
stepp = ParagraphStyle("step", parent=body, spaceAfter=0)


def P(text, style=body):
    return Paragraph(text, style)


def steps(items):
    """A numbered list of steps."""
    rows = [[P(f"{i}", num), P(t, stepp)] for i, t in enumerate(items, 1)]
    t = Table(rows, colWidths=[8 * mm, None])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    return t


def table(head, rows, widths):
    data = [[P(h, cellb) for h in head]] + [[P(c, cell) for c in r] for r in rows]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), SOFT), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("LEFTPADDING", (0, 0), (-1, -1), 6)]))
    return t


def note(text):
    t = Table([[P(text, cell)]], colWidths=[None])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), SOFT), ("LINEBEFORE", (0, 0), (0, -1), 3, ACC),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 7),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    return t


def shot(name, caption, width=170 * mm):
    f = SHOTS / name
    img = Image(str(f), width=width, height=width * 900 / 1440)
    frame = Table([[img]], colWidths=[width])
    frame.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return KeepTogether([frame, Spacer(1, 3), P(caption, small), Spacer(1, 6)])


def k(text):
    """A button or menu name, as it appears on screen."""
    return f"<b>{text}</b>"


def on_page(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8.5)
    canvas.setFillColor(MUTE)
    if doc.page > 1:
        canvas.drawString(20 * mm, 12 * mm, f"Floorplan CAD {VERSION} for Windows: using it with Claude")
        canvas.drawRightString(190 * mm, 12 * mm, str(doc.page))
    canvas.setFillColor(ACC)
    canvas.rect(0, A4[1] - 4 * mm, A4[0], 4 * mm, stroke=0, fill=1)
    canvas.restoreState()


def build():
    s = []
    # ---- cover -------------------------------------------------------------------------------------
    s += [Spacer(1, 30 * mm), P("Floorplan CAD", title), Spacer(1, 4),
          P(f"The Windows app, with Claude &nbsp;·&nbsp; version {VERSION}", sub), Spacer(1, 10 * mm),
          P("Floorplan CAD draws floor plans that follow your rules, reads your AutoCAD drawings and turns them into "
            "3D. Claude does the drawing: you describe a house, or hand it a client's DXF, and it builds the plan, "
            "checks it, and makes the CAD file and the 3D models. The app is where you see and manage all of it: "
            "every file with a page of its own, the rules, the materials and a live 3D view."),
          Spacer(1, 4 * mm),
          table(["This guide covers", ""],
                [["1. Installing the app", "the one file to run, and the first-time Windows warning"],
                 ["2. Connecting Claude", "one button in the app installs the Claude extension"],
                 ["3. The app window", "files, pages, 3D, materials and rules"],
                 ["4. Working with Claude", "what to ask, the ready-made prompts, importing a client's drawing"],
                 ["5. Updating and uninstalling", ""],
                 ["6. If something goes wrong", "the common problems and their fixes"]],
                [55 * mm, 115 * mm]),
          Spacer(1, 8 * mm),
          P("<b>What you need</b>", h2),
          table(["", ""],
                [["Windows", "Windows 10 or 11, 64-bit"],
                 ["The app", f"<b>FloorplanCAD-{VERSION}-Setup.exe</b> (about 110 MB). It holds everything, the "
                             "Claude extension included: there is nothing else to download for Floorplan CAD."],
                 ["Claude Desktop", "the Claude app for Windows, from <b>claude.ai/download</b>, signed in to your "
                                    "Claude account"]],
                [35 * mm, 135 * mm]),
          PageBreak()]

    # ---- 1. install --------------------------------------------------------------------------------
    s += [P("1. Installing the app", h1),
          steps([f"Double-click <b>FloorplanCAD-{VERSION}-Setup.exe</b>.",
                 f"The first time, Windows may show <i>Windows protected your PC</i>. The installer is not signed "
                 f"with a paid code-signing certificate, so SmartScreen doesn't know it yet. Click {k('More info')}, "
                 f"then {k('Run anyway')}.",
                 f"Click {k('Next')}, keep the suggested folder, and click {k('Install')}. It installs for you alone, "
                 "so Windows does not ask for an administrator password.",
                 f"Leave {k('Open Floorplan CAD')} ticked and click {k('Finish')}."]),
          Spacer(1, 4),
          P("You now have <b>Floorplan CAD</b> in the Start menu and on the desktop. The program files live in "
            "<font face='Courier'>%LOCALAPPDATA%\\Programs\\Floorplan CAD</font>; your plans never go there."),
          note("The app shows its pages in its own window using Microsoft Edge WebView2, which is part of Windows 10 "
               "and 11. On the rare PC without it, the app opens the same pages in your web browser instead and "
               "shows a small box saying so; keep that box open while you work, and click OK in it to quit. "
               "Installing <i>Microsoft Edge WebView2 Runtime</i> from Microsoft gives you the app window back."),
          Spacer(1, 6),

          # ---- 2. connect -----------------------------------------------------------------------------
          P("2. Connecting Claude", h1),
          P("Claude uses Floorplan CAD through an <i>extension</i>: a small add-on to Claude Desktop that gives Claude "
            "the drawing tools. The extension travels inside the app, so you install it from the app."),
          steps(["Install Claude Desktop from <b>claude.ai/download</b> if you haven't, open it once and sign in.",
                 f"Open Floorplan CAD. In the top right it says {k('Not in Claude Desktop yet')}. Click "
                 f"{k('Install in Claude Desktop')}.",
                 f"Claude Desktop comes to the front with an install box for Floorplan CAD. The <b>plans folder</b> is "
                 f"already filled in: it's where Claude saves everything and where the app looks. Click {k('Install')}.",
                 f"Back in the app, the label turns green: {k('In Claude Desktop · extension ' + VERSION)}.",
                 "Quit Claude Desktop fully (right-click its icon by the clock, then Quit) and open it again, so it "
                 "picks up the new tools."]),
          Spacer(1, 4),
          note("<b>One folder for both.</b> The app always shows the folder chosen for the Claude extension, so "
               "everything Claude makes appears in the app within a few seconds, and anything you put in that folder "
               "(a client's DXF, say) Claude can see. To use another folder, change it in Claude Desktop: Settings, "
               "Extensions, Floorplan CAD. The app follows."),
          Spacer(1, 4),
          P("To check it worked, start a new chat in Claude Desktop and ask: <i>“What Floorplan CAD tools do you "
            "have?”</i> Claude should list tools such as new_plan, import_dxf, export_3d and list_files."),
          PageBreak()]

    # ---- 3. app window -----------------------------------------------------------------------------
    s += [P("3. The app window", h1),
          shot("1-files-w.png", "The Files tab. Left: everything in the plans folder, grouped by plan, newest first. "
                                "Right: the page for the file you picked, here a plan with its numbers, its 2D drawing "
                                "and a 3D model you can turn."),
          table(["Part of the window", "What it does"],
                [["Top bar", f"Whether Claude Desktop has the extension, and the button to install or update it. "
                             f"{k('Open settings folder')} opens the folder where your rules and materials are kept."],
                 ["Files tab", "Every file you or Claude made. Click one for its page. The list refreshes by itself "
                               f"while Claude works. {k('Open plans folder')} opens it in File Explorer."],
                 ["A file's page", f"What the file holds and a picture of it. {k('Download')} saves a copy to "
                                   f"Downloads; {k('Show in folder')} opens File Explorer at the file. On a plan, "
                                   f"{k('Use in Materials and Rules')} loads it into the other two tabs."],
                 ["Materials tab", "What the 3D model is made of: walls, floors per room type, doors, glass, stairs, "
                                   "furniture. Click a part, then a material; the 3D view changes as you click."],
                 ["Rules tab", "The limits every plan is checked against: wall thicknesses, heights, minimum room "
                               "sizes, window sizes, which rooms may connect. Claude follows the same rules."]],
                [38 * mm, 132 * mm]),
          PageBreak(),
          P("What each kind of file is", h2),
          table(["File", "What it is", "Opens in"],
                [["<b>.json</b> plan", "The plan itself: rooms, doors, windows, stairs, furniture. Claude edits it.",
                  "this app (its page), Claude"],
                 ["<b>.dxf</b> drawing", "The CAD drawing, in layers, at 1:1 in millimetres.",
                  "AutoCAD, BricsCAD, DraftSight, LibreCAD"],
                 ["<b>.png</b> picture", "A picture of the plan or of the 3D model, for sending.",
                  "anything"],
                 ["<b>.html</b> 3D viewer", "A 3D model in one file you can send: it opens in any browser, offline.",
                  "this app, any browser"],
                 ["<b>.glb</b> 3D model", "The 3D model for 3D programs.", "Blender, Windows 3D Viewer, phones"],
                 ["<b>.ifc</b> BIM model", "The model with walls, slabs, doors and spaces as building objects.",
                  "Revit, ArchiCAD, BIMvision"]],
                [32 * mm, 85 * mm, 53 * mm]),
          Spacer(1, 8),
          shot("4-viewer-w.png", f"A 3D viewer file's page: the model itself, live. {k('Full screen')} fills the "
                                 "window (Esc comes back). View buttons, floors and the cut-height slider let you look "
                                 "inside; double-click a room to fly to it."),
          PageBreak(),
          shot("3-materials-w.png", "Materials: pick a part on the left, then a material from the library below it. "
                                    "Give one room type its own floor (tiles in bathrooms, say). Your own materials "
                                    "can be added from a photo."),
          shot("2-rules-w.png", f"Rules: change a number and every check, export and 3D view uses it at once. "
                                f"{k('Download my rules')} saves them as one file to send to a colleague; "
                                f"{k('Load rules from a file…')} uses theirs (yours are kept as a backup)."),
          PageBreak()]

    # ---- 4. with Claude ----------------------------------------------------------------------------
    s += [P("4. Working with Claude", h1),
          P("Talk to Claude in Claude Desktop the way you would brief a draughtsperson. It reads the rules, draws the "
            "plan, checks it, fixes what breaks the rules, and looks at the result before showing you. Whatever it "
            "makes lands in the plans folder and appears in the app."),
          P("Things to ask", h2),
          table(["You say", "Claude"],
                [["“Draw a 3 bedroom house on a 12 × 18 m plot, open kitchen, one bathroom attached to the master "
                  "bedroom.”", "draws it, checks it against the rules, shows you a picture and saves the plan"],
                 ["“Add a second floor with two bedrooms and a stair.”", "adds the storey and a stair that fits"],
                 ["“Make the living room 1 m wider and move the main door to the east wall.”",
                  "edits the plan and checks it again"],
                 ["“Furnish it.”", "places beds, sofas, tables and kitchen fittings, clear of the doors"],
                 ["“Export it for AutoCAD.”", "writes the DXF; it refuses while rule errors remain, unless you say "
                                              "to export anyway"],
                 ["“Make it 3D, with oak floors and grey tiles in the bathrooms.”",
                  "sets the materials and writes the 3D viewer, the GLB and the IFC"],
                 ["“Go through my files.” / “Show me the house from yesterday.”",
                  "lists the plans folder and looks at the files, so earlier work is never lost"],
                 ["“Open it in the app.”", "opens that file's page (in your browser when Claude opens it)"]],
                [80 * mm, 90 * mm]),
          Spacer(1, 6),
          P("Ready-made prompts", h2),
          P(f"For the common jobs there are prompts that give Claude the full list of steps. In a Claude Desktop "
            f"chat, click {k('+')} in the message box, then {k('Floorplan CAD')}, and pick one. Fill in the short "
            f"form (most fields are optional) and send."),
          table(["Prompt", "Asks for", "What Claude does"],
                [["<b>Make a floor plan</b>", "the brief; plot size and storeys if you know them",
                  "a rule-checked plan with furniture, in 2D and 3D"],
                 ["<b>Import a CAD drawing</b>", "the DXF's name",
                  "reads it, tells you what it found and what looks wrong, makes the 3D files"],
                 ["<b>Go through my files</b>", "anything to look out for",
                  "one line per plan with its problems; changes nothing"],
                 ["<b>Make it 3D</b>", "the plan; materials if you like", "the 3D viewer, GLB and IFC"],
                 ["<b>Check a plan</b>", "the plan", "explains each problem and the smallest fix; changes nothing"]],
                [40 * mm, 55 * mm, 75 * mm]),
          PageBreak(),
          P("Starting from a client's AutoCAD drawing", h2),
          steps(["In AutoCAD, save the drawing as <b>DXF</b> (Save As, then pick AutoCAD DXF). A DWG can't be read "
                 "directly.",
                 f"Put the DXF in the plans folder. In the app, {k('Open plans folder')} takes you there; the file "
                 "shows up in the Files tab, and its page draws it the way AutoCAD would and lists its layers.",
                 "In Claude Desktop, ask <i>“Import ground-floor.dxf and make it 3D”</i>, or use the "
                 "<b>Import a CAD drawing</b> prompt.",
                 "Claude finds the rooms from their labels and walls, the doors, windows and the stair, and shows you "
                 "the drawing with the rooms it found in red. It compares each room with the size written in the "
                 "drawing and tells you what doesn't match.",
                 "Check what it reports, tell it what to correct, then ask for the 3D files. They appear in the app "
                 "under the plan's name."]),
          Spacer(1, 4),
          note("Drawings import best when walls are on their own layer and rooms are labelled with a name and size "
               "(for example <i>BEDROOM 12'0\" X 14'0\"</i>). Claude reads the units the drawing declares; if the "
               "sizes come out ten or twenty-five times off, tell it the drawing's units."),
          Spacer(1, 8),

          # ---- 5. update ------------------------------------------------------------------------------
          P("5. Updating and uninstalling", h1),
          table(["To", "Do this"],
                [["Update the app", "Run the new Setup.exe; it replaces the old version. Your plans, rules and "
                                    "materials stay as they are."],
                 ["Update Claude's extension", f"After updating the app, its top bar shows "
                                               f"{k("Update Claude extension to …")}: click it, then "
                                               f"{k('Update')} in Claude Desktop, and restart Claude Desktop."],
                 ["Uninstall", "Settings, Apps, Installed apps, <b>Floorplan CAD</b>, Uninstall. The plans folder "
                               "is left alone. To remove Claude's extension too: Claude Desktop, Settings, "
                               "Extensions."]],
                [45 * mm, 125 * mm]),
          PageBreak(),

          # ---- 6. troubleshooting --------------------------------------------------------------------
          P("6. If something goes wrong", h1),
          table(["What you see", "What to do"],
                [["<i>Windows protected your PC</i> when installing", f"{k('More info')}, then {k('Run anyway')}. "
                                                                       "It appears because the installer isn't "
                                                                       "code-signed."],
                 ["The app opens in the web browser, not its own window",
                  "This PC lacks Microsoft Edge WebView2. Everything still works in the browser; install the "
                  "<i>WebView2 Runtime</i> from Microsoft for the window."],
                 [f"{k('Install in Claude Desktop')} says Claude Desktop isn't installed",
                  "Install it from claude.ai/download, open it once, sign in, then click the button again."],
                 ["Claude says it has no Floorplan CAD tools",
                  "Quit Claude Desktop fully (from the icon by the clock) and reopen it. Check Settings, "
                  "Extensions: Floorplan CAD should be there and switched on."],
                 ["Claude's files don't appear in the app",
                  "They appear within a few seconds. If not, Claude and the app are using different folders: the "
                  "folder at the bottom left of the app must match the one in Claude Desktop's extension settings."],
                 ["A plan won't export", "It still breaks a rule. Ask Claude to fix the errors, use the "
                                         "<b>Check a plan</b> prompt to see them explained, or say “export it "
                                         "anyway”."],
                 ["A drawing imports with rooms missing or the wrong size",
                  "Tell Claude which rooms are wrong and their real size, or the drawing's units. Drawings with "
                  "walls on their own layer and labelled rooms import best."],
                 ["Rules got into a bad state", f"Rules tab: the arrow next to a value puts it back. A file you "
                                                f"loaded replaced yours: the old ones are kept as "
                                                f"<font face='Courier'>rules.yaml.bak</font> in the settings folder."]],
                [62 * mm, 108 * mm]),
          Spacer(1, 10),
          P("Screens in this guide show a sample two-storey house. Your window looks the same, with your own folder "
            "and files.", small)]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=20 * mm, title="Floorplan CAD for Windows: using it with Claude",
                            author="Floorplan CAD", subject=f"Floorplan CAD {VERSION} user guide")
    doc.build(s, onFirstPage=on_page, onLaterPages=on_page)
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    build()
