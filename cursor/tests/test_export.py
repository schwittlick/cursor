from unittest.mock import Mock, patch

import pytest

from cursor.algorithm.color.copic import Color
from cursor.collection import Collection
from cursor.device import PlotterType
from cursor.export import STEP_IMAGE, STEP_PLOT, STEP_SVG, ExportConfig, Exporter, ExportWrapper
from cursor.path import Path as CursorPath


@pytest.fixture
def sample_collection():
    p1 = CursorPath()
    p1.add(3, 5)
    p1.add(5, 9)
    p1.add(3, 10)
    p1.pen_select = 1

    p2 = CursorPath()
    p2.add(1, 6)
    p2.add(3, 5)
    p2.add(3, 8)
    p2.pen_select = 2

    pc = Collection()
    pc.add(p1)
    pc.add(p2)
    return pc


@pytest.fixture
def export_wrapper(sample_collection):
    return ExportWrapper(
        sample_collection,
        PlotterType.HP_7470A_A4,
        25,
        "test",
        "111",
        keep_aspect_ratio=False,
    )


def test_export_wrapper_initialization(export_wrapper):
    assert export_wrapper.paths is not None
    assert export_wrapper.ptype == PlotterType.HP_7470A_A4
    assert export_wrapper.margin == 25
    assert export_wrapper.name == "test"
    assert export_wrapper.suffix == "111"
    assert export_wrapper.keep_aspect_ratio is False


def test_export_wrapper_fit(export_wrapper):
    with patch.object(Exporter, "fit") as mock_fit:
        export_wrapper.fit()
        mock_fit.assert_called_once()


def test_export_wrapper_ex(export_wrapper):
    with patch.object(Exporter, "run") as mock_run:
        export_wrapper.ex()
        mock_run.assert_called_once()


def test_export_wrapper_ex_reversed(export_wrapper):
    export_wrapper.export_reversed = True
    with patch.object(Exporter, "run") as mock_run, patch.object(Collection, "reverse") as mock_reverse:
        export_wrapper.ex()
        assert mock_run.call_count == 2
        mock_reverse.assert_called_once()


@pytest.fixture
def exporter(sample_collection):
    exp = Exporter(sample_collection)
    exp.cfg = ExportConfig(PlotterType.HP_7470A_A4, 25, None, False, False, True)
    exp.name = "test"
    exp.suffix = "111"
    exp.gcode_speed = None
    exp.keep_aspect_ratio = False
    return exp


def test_exporter_initialization(exporter):
    assert exporter.collection is not None
    assert exporter.cfg is not None
    assert exporter.name == "test"
    assert exporter.suffix == "111"
    assert exporter.gcode_speed is None
    assert exporter.keep_aspect_ratio is False


def test_exporter_fit(exporter):
    with patch.object(Collection, "fit") as mock_fit:
        exporter.fit()
        mock_fit.assert_called_once()


def test_exporter_print_pen_move_distances(exporter, caplog):
    exporter.print_pen_move_distances(exporter.collection)
    assert "Total pen-down distance:" in caplog.text
    assert "Total pen-up distance:" in caplog.text


@pytest.mark.parametrize(
    "format_type, export_method",
    [
        (PlotterType.HP_7470A_A4, "_export_hpgl"),
        (PlotterType.ROLAND_DXY990, "_export_hpgl"),
        (PlotterType.AXIDRAW, "_export_svg"),
        (PlotterType.DIY_PLOTTER, "_export_gcode"),
        (PlotterType.TEKTRONIX_4662, "_export_tek"),
        (PlotterType.DIGIPLOT_A1, "_export_digi"),
    ],
)
def test_exporter_run(exporter, format_type, export_method):
    exporter.cfg.type = format_type
    with patch.object(Exporter, export_method) as mock_export:
        exporter.run()
        mock_export.assert_called()


def test_exporter_run_tells_its_steps_in_order(exporter):
    told = []
    exporter.on_step = told.append
    exporter.cfg.export_jpg_preview = exporter.cfg.export_svg_preview = True
    with (
        patch.object(Exporter, "export_jpeg_preview"),
        patch.object(Exporter, "export_svg_preview"),
        patch.object(Exporter, "_export_hpgl"),
    ):
        exporter.run()
        assert told == [STEP_IMAGE, STEP_SVG, STEP_PLOT]
        exporter.cfg.export_jpg_preview = exporter.cfg.export_svg_preview = False
        exporter.run()
        assert told[3:] == [STEP_PLOT]
        exporter.on_step = None
        exporter.run()
        assert len(told) == 4


def test_export_wrapper_hands_the_step_listener_on(sample_collection):
    told = []
    wrapper = ExportWrapper(sample_collection, PlotterType.HP_7470A_A4, 25, "test", "111", on_step=told.append)
    assert wrapper.exp.on_step == told.append


def test_exporter_generate_filename(exporter):
    filename = exporter._generate_filename("layer1")
    assert exporter.name in filename
    assert exporter.suffix in filename
    assert "layer1" in filename


def test_export_jpeg_preview(exporter):
    with patch("cursor.export.JpegRenderer") as mock_jpeg_renderer:
        exporter.export_jpeg_preview()
        mock_jpeg_renderer.assert_called_once()


def test_export_svg_preview(exporter):
    with patch("cursor.export.SvgRenderer") as mock_svg_renderer:
        exporter.export_svg_preview()
        mock_svg_renderer.assert_called_once()


def test_export_svg_preview_leaves_widths_alone(exporter):
    widths = [path.width for path in exporter.collection]
    with patch("cursor.export.SvgRenderer"):
        exporter.export_svg_preview()
    assert [path.width for path in exporter.collection] == widths


def test_export_source(exporter, tmp_path):
    with patch("cursor.export.DataDirHandler") as mock_data_dir_handler:
        mock_data_dir_handler().source.return_value = tmp_path
        exporter.export_source()
        assert len(list(tmp_path.glob("*.py"))) == 1


def test_export_copic_color_mapping(exporter):
    mock_color = Mock(spec=Color)
    mock_color.as_rgb.return_value = (255, 0, 0)
    exporter.collection.properties["pen_mapping"] = {"layer1": {1: mock_color, 2: mock_color}}
    with patch("cursor.export.PdfRenderer") as mock_pdf_renderer:
        exporter.export_pdf_annotations("test", {"layer1": exporter.collection})
    mock_pdf_renderer.assert_called_once()


if __name__ == "__main__":
    pytest.main()
