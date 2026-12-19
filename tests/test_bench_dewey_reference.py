"""Run the bench form with a local API stub. No deployment or credentials."""

from pathlib import Path

from jinja2 import Template

from bloom_lims.schemas.bench import BenchTubeQuantInput


def test_pasted_dewey_receipt_reaches_bench_api(page):
    root = Path(__file__).resolve().parents[1]
    source = (root / "templates/modern/bench.html").read_text()
    form = source.split("{% block content %}")[1].split(
        '{% include "modern/labware_config.html"'
    )[0]
    markup = Template(
        form.replace('{% include "modern/bench_library_tools.html" %}', "")
    ).render(
        user={"email": "staff", "tenant_id": "lab"}, page_config={"can_write": True}
    )
    page.route(
        "https://bench.test/**",
        lambda route: route.fulfill(content_type="text/html", body=markup),
    )
    page.goto("https://bench.test/bench?item=fixture")
    page.add_script_tag(
        content="""
        window.BloomOrderedBench = () => ({show() {}});
        window.BloomAPI = {
          config: {can_write:true,labware_api_base:'/read',lab_actions_api_base:'/write'},
          text: (tag, value) => Object.assign(document.createElement(tag), {textContent:value}),
          objectLink: value => document.createTextNode(value),
          request: async (url, opts) => {
            if (opts?.method === 'POST') {
              window.submission = opts.body;
              return {operation_receipt_euid:'receipt'};
            }
            return {euid:'fixture',stage:'quant',state:'claimed',assigned_to:'staff',
              source_material_euid:'portion',origin:'research',
              source_location:{holder_type:'tube',holder_euid:'tube'}};
          }
        };
    """
    )
    page.add_script_tag(path=str(root / "static/js/bench.js"))
    page.get_by_text("Select quant file", exact=True).click()
    file = page.locator('input[name="file"]')
    file.evaluate("""el => {
      const data = new DataTransfer();
      data.setData('text/plain', JSON.stringify({artifact_euid:'file', euid_spec_version:'1.0.1',
        location_revision:7, version_id:null, tenant_id:null}));
      el.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data,cancelable:true}));
    }""")
    for key in ("tube_euid_column", "value_column", "gdna_euid_column", "unit"):
        page.locator(f'#bench-fields input[name="{key}"]').fill(key)
    page.get_by_role("button", name="Submit for decision").click()
    payload = BenchTubeQuantInput.model_validate(page.evaluate("window.submission"))
    assert payload.quant_file.target_euid_spec_version == "1.0.1"
    assert payload.quant_file.revision == "7"
    assert payload.quant_file.target_tenant_id is None
