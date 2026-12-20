"""
Test suite for colonisation module of BGS-Tally.
"""

import pytest # type: ignore
import shutil
import json
from pathlib import Path
from time import sleep
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

from bgstally.windows import progress
from bgstally.constants import BuildState

SHORT_DELAY = 0.01

@pytest.fixture
def pre_start():
    """Reset colonisation.json before the plugin starts."""
    def init(request, harness) -> None:
        # Initialize colonisation state - use parametrized filename if provided
        Path(Path(__file__).parent / "otherdata" / "colonisation.json").unlink(missing_ok=True)
        colonisation_init_file = getattr(request, 'param', 'colonisation_init.json')
        if colonisation_init_file != 'None':
            shutil.copy(Path(__file__).parent / "config" / colonisation_init_file,
                        Path(__file__).parent / "otherdata" / "colonisation.json")

    return init

class TestColonisationInitialization:
    @pytest.mark.parametrize('harness', ['None', 'colonisation_empty.json', 'colonisation-5.4.0.json', 'colonisation-5.5.0.json'], indirect=True)
    def test_save_files(self, harness) -> None:
        """ Test that the plugin initializes correctly with no existing data and doesn't save an empty overview. """
        assert isinstance(harness.plugin.colonisation.systems, list)
        assert len(harness.plugin.ui.window_progress.columns) == 4

    def test_load_base_types_and_costs(self, harness) -> None:
        c = harness.plugin.colonisation
        c._load_base_types()
        assert isinstance(c.base_types, dict)
        assert 'Asteroid Base' in c.base_types

        assert isinstance(c.base_costs, dict)
        assert 'Hub' in c.base_costs

class TestColonisationMethods:
    """Synthetic tests of individual colonisation functions."""

    def test_body_name(self, harness) -> None:
        c = harness.plugin.colonisation
        name = c.body_name('Bleae Thua ED-D c12-5', 'Bleae Thua ED-D c12-5 8 b')
        assert name == '8 b'

    def test_get_base_type(self, harness) -> None:
        c = harness.plugin.colonisation

        asteroid = c.get_base_type('Asteroid Base')
        assert asteroid.get('Category') == 'Starport'

        layout = c.get_base_type('Dec Truss')
        assert layout.get('Type') == "Dodecahedron Starport"

        layout = c.get_base_type('NoneExistent')
        assert layout == {}

    def test_get_base_types(self, harness) -> None:
        c = harness.plugin.colonisation

        for t, count in {'Any': 55, 'Initial': 11, 'Starport': 5, 'Ports': 6, 'Settlement': 18, 'Nonexistent': 0}.items():
            types = c.get_base_types(t)
            assert isinstance(types, list)
            assert len(types) == count

    def test_get_base_layouts(self, harness) -> None:
        c = harness.plugin.colonisation

        for l, count in {'Any': 110, 'Installation': 31, 'Satellite': 3, 'Nonexistent': 0}.items():
            layouts = c.get_base_layouts(l)
            assert isinstance(layouts, list)
            assert len(layouts) == count

    def test_get_all_systems(self, harness) -> None:
        c = harness.plugin.colonisation
        systems = c.get_all_systems()
        assert isinstance(systems, list)
        assert len(systems) == 1
        assert systems[0].get('Name') == c.systems[0].get('Name')

    def test_get_system(self, harness) -> None:
        c = harness.plugin.colonisation
        sys = c.systems[0]
        for k, v in sys.items():
            assert c.get_system(k, v) == sys
        assert c.get_system('NonexistentKey', 'NonexistentValue') is None

    def test_get_system_tracking(self, harness) -> None:
        c = harness.plugin.colonisation
        # Make sure we only have two builds so we can do the three states
        c.systems[0]['Builds'] = c.systems[0]['Builds'][0:2]
        sys = c.systems[0]

        for b in sys['Builds']: b['Track'] = False
        for i, state in enumerate(['None', 'Partial', 'All']):
            if i > 0: sys['Builds'][i-1]['Track'] = True
            res = c.get_system_tracking(sys)
            assert res == state

    def test_find_system(self, harness) -> None:
        c = harness.plugin.colonisation
        sys = c.systems[0]
        for k in ['SystemAddress', 'StarSystem', 'Name']:
            assert c.find_system({k: sys[k]}) == sys
            assert c.find_system({k: 'NonexistentValue'}) is None

    def test_find_or_create_system(self, harness) -> None:
        """ Test system find or addition """
        c = harness.plugin.colonisation
        syscount:int = len(c.systems)

        # Existing system
        data:dict = {'Name': c.systems[0]['Name']}
        found:dict = c.find_or_create_system(data)
        assert len(c.systems) == syscount
        assert found['Name'] == data['Name']

        # New system
        data:dict = {'Name': 'Test System', 'StarSystem': 'Test StarSystem'}
        found:dict = c.find_or_create_system(data)

        assert len(c.systems) == syscount + 1
        assert found['Name'] == data['Name']
        assert found['StarSystem'] == data['StarSystem']
        assert found['Builds'] == []

    def test_add_system(self, harness) -> None:
        """ Test system creation """
        c = harness.plugin.colonisation
        syscount:int = len(c.systems)
        data:dict = {'Name': 'Test System', 'StarSystem': 'Test StarSystem'}
        c.add_system(data, False, False)

        assert len(c.systems) == syscount + 1
        assert c.systems[syscount]['Name'] == 'Test System'
        assert c.systems[syscount]['StarSystem'] == 'Test StarSystem'
        assert c.systems[syscount]['Builds'] == []

    def test_add_system_duplicate(self, harness) -> None:
        """ Adding a plan for an already planned star system returns the existing plan """
        c = harness.plugin.colonisation
        existing:dict = c.systems[0]
        syscount:int = len(c.systems)

        with patch('bgstally.colonisation.RavenColonial') as rc:
            system:dict = c.add_system({'Name': 'Dup Plan', 'StarSystem': existing['StarSystem']}, False, True)

        assert system is existing
        assert len(c.systems) == syscount
        rc.return_value.upsert_system.assert_not_called()

    def test_modify_system(self, harness) -> None:
        """ Test system modification """
        c = harness.plugin.colonisation
        data:dict = {'Name': 'Test System'}

        c.modify_system(0, {'Name': 'Renamed'})
        assert c.systems[0]['Name'] == 'Renamed'

        c.modify_system(0, {'StarSystem': 'Nowhere'})

        assert c.systems[0]['StarSystem'] == 'Nowhere'
        assert c.systems[0]['SystemAddress'] == None

    def test_remove_system(self, harness) -> None:
        """ Test system removal """
        c = harness.plugin.colonisation
        syscount:int = len(c.systems)
        data:dict = {'Name': 'Test System'}

        c.add_system(data, False, False)
        assert len(c.systems) == syscount + 1
        c.remove_system(syscount)
        assert len(c.systems) == syscount

    def test_get_body(self, harness) -> None:
        c = harness.plugin.colonisation
        sys = c.systems[0]
        body = sys['Bodies'][0]
        assert c.get_body(sys, body['bodyId']) == body
        assert c.get_body(sys, 'NonexistentID') is None

    def test_get_bodies(self, harness) -> None:
        c = harness.plugin.colonisation
        sys = c.systems[0]

        for type, count in {'All': len(sys['Bodies']), 'Surface': 0, 'Orbital': len(sys['Bodies'])}.items():
            bodies = c.get_bodies(sys, type)
            assert isinstance(bodies, list)
            assert len(bodies) == count

    def test_find_build(self, harness) -> None:
        """ This function does a lot of important matching so there are many scenarios to test """
        c = harness.plugin.colonisation
        system = c.systems[0]
        build = system['Builds'][0]

        # By ID
        found_build:dict = c.find_build(system, {'BuildID': build['BuildID']})
        assert found_build is not None
        assert found_build['BuildID'] == build['BuildID']

        # By Name
        found_build:dict = c.find_build(system, {'Name': build['Name']})
        assert found_build is not None
        assert found_build['BuildID'] == build['BuildID']

        # By Colonisation Ship (always matches the first build in the system)
        found_build:dict = c.find_build(system, {'Name': 'System Colonisation Ship: Dummy'})
        assert found_build is not None
        assert found_build['BuildID'] == build['BuildID']

        # By Name that matches a construction site
        found_build:dict = c.find_build(system, {'Name': f'Surface Construction Site: {system["Builds"][-1]["Name"]}'})
        assert found_build is not None
        assert found_build['BuildID'] == system['Builds'][-1]['BuildID']

        data:dict = {"Track": "No", "State": "Planned", "Base Type": "Industrial Outpost", "Name": "Plan Name",
                             "Body": "B 7", "Layout": "Vulcan", "BodyNum": 30, "Location": "Orbital", "Readonly": False}
        c.add_build(system, data, True)

        # A planned build that is now in progress with a name that doesn't match but we have a plan of the right type
        # that we haven't visited yet.
        found_build:dict = c.find_build(system, {'Name': 'Orbital Construction Site: Build Name', 'State': 'Progress', 'Body': 'B 7'})
        assert found_build is not None
        assert found_build['Name'] == "Plan Name"

        # A build that doesn't match because the location is wrong.
        system['Builds'][-1] = data
        found_build:dict = c.find_build(system, {'Name': 'Planetary Construction Site: Build Name', 'State': 'Progress', 'Body': 'B 6'})
        assert found_build is None

        # A build that doesn't match because the body is wrong.
        system['Builds'][-1] = data
        found_build:dict = c.find_build(system, {'Name': 'Orbital Construction Site: Build Name', 'State': 'Progress', 'Body': 'B 6'})
        assert found_build is None

        # A build that doesn't match because the existing build has already been visited.
        system['Builds'][-1] = data
        system['Builds'][-1]['MarketID'] = '1233445667'
        found_build:dict = c.find_build(system, {'Name': 'Orbital Construction Site: Build Name', 'State': 'Progress', 'Body': 'B 7'})
        assert found_build is None

    def test_add_build(self, harness) -> None:
        """ Test build creation """
        c = harness.plugin.colonisation

        system:dict = c.systems[0]
        new_build:dict = {"Track": "No", "State": "Planned", "Base Type": "Industrial Outpost", "Name": "Goddard Sanctuary",
                          "Body": "B 7", "MarketID": 4224499459, "StationEconomy": "Extraction", "Layout": "Vulcan",
                          "BuildID": "&4224499459", "BodyNum": 30, "Location": "Orbital", "Readonly": True}

        build:dict = c.add_build(system, new_build, False)
        assert build is not None
        assert build['Name'] == new_build['Name']
        assert build['Base Type'] == new_build['Base Type']
        assert build['State'] == new_build['State']
        assert build['MarketID'] == new_build['MarketID']

    def test_modify_build(self, harness) -> None:
        """ Test build modification """
        c = harness.plugin.colonisation

        system:dict = c.systems[0]
        build:dict = system['Builds'][0]
        assert build['Name'] != 'Renamed Build'
        c.modify_build(system, build['BuildID'], {'Name': 'Renamed Build', 'Base Type': 'Scientific Outpost'}, False)
        assert build['Name'] == 'Renamed Build'
        assert build['Base Type'] == 'Scientific Outpost'

        c.modify_build(system, "&1111111111", {'Name': 'Error Name'}, False)
        for b in system['Builds']:
            assert b['Name'] != 'Error Name'

    def test_move_build(self, harness) -> None:
        """ Test build order change """
        c = harness.plugin.colonisation

        system:dict = c.systems[0]
        new_build:dict = {"Track": "No", "State": "Planned", "Base Type": "Industrial Outpost", "Name": "Goddard Sanctuary",
                          "Body": "B 7", "MarketID": 4224499459, "StationEconomy": "Extraction", "Layout": "Vulcan",
                          "BuildID": "&4224499459", "BodyNum": 30, "Location": "Orbital", "Readonly": True}

        build:dict = c.add_build(system, new_build, False)
        bone = system['Builds'][0]
        btwo = system['Builds'][1]

        c.move_build(system, 0, 1)

        assert system['Builds'][0]['BuildID'] == btwo['BuildID']
        assert system['Builds'][1]['BuildID'] == bone['BuildID']

    def test_remove_build(self, harness) -> None:
        """ Test build removal """
        c = harness.plugin.colonisation

        system:dict = c.systems[0]

        buildc:int = len(system['Builds'])
        new_build:dict = {"Track": "No", "State": "Planned", "Base Type": "Industrial Outpost", "Name": "Goddard Sanctuary",
                          "Body": "B 7", "MarketID": 4224499459, "StationEconomy": "Extraction", "Layout": "Vulcan",
                          "BuildID": "&4224499459", "BodyNum": 30, "Location": "Orbital", "Readonly": True}

        build:dict = c.add_build(system, new_build, False)
        assert len(system['Builds']) == buildc + 1
        c.remove_build(system, build['BuildID'], False)
        assert len(system['Builds']) == buildc

    @pytest.mark.parametrize('silent,delproj,state,deleted', [
        (False, False, BuildState.PROGRESS, False),
        (True, True, BuildState.PROGRESS, False),
        (False, True, BuildState.COMPLETE, False),
        (False, True, BuildState.PROGRESS, True),
    ])
    def test_remove_build_project(self, harness, silent, delproj, state, deleted) -> None:
        """ RC project is only deleted when explicitly requested for an in-progress build """
        c = harness.plugin.colonisation
        system:dict = c.systems[0]
        build:dict = c.add_build(system, {"Base Type": "Industrial Outpost", "Name": "Proj Test", "MarketID": 4224499460,
                                          "BuildID": "&4224499460", "State": state, "ProjectID": "proj-1"}, True)

        with patch('bgstally.colonisation.RavenColonial') as rc, patch.dict(system, {'RCSync': True}):
            c.remove_build(system, build['BuildID'], silent, delproj)

        assert rc.return_value.delete_project.called == deleted
        assert c.find_build(system, {'BuildID': '&4224499460'}) == None

    def test_set_base_type(self, harness) -> None:
        c = harness.plugin.colonisation

        sys = c.systems[0]
        buildid = sys['Builds'][0]['BuildID']
        type = sys['Builds'][0]['Base Type']
        c.set_base_type(sys, buildid, 'Scientific Outpost')

        assert sys['Builds'][0]['Base Type'] == 'Scientific Outpost'

    def test_get_cost(self, harness) -> None:
        """ Get base costs for various base types"""
        c = harness.plugin.colonisation

        for v, amt in {'Dodecahedron Starport': [63342, 74062],
                       'Pirate Outpost': [5588, 6660],
                       'Civilian Planetary Outpost': [10164, 10164],
                       'Agriculture Tier 1 Sml': [768, 768],
                       'Extraction Tier 2 Lrg': [3084, 3084],
                       'Space Bar': [2483, 2483]}.items():
            for i, a in enumerate(amt):
                cost = c._get_cost(v, bool(i))
                assert isinstance(cost, dict)
                assert 'steel' in cost
                assert cost['steel'] == a

        cost = c._get_cost('Dummy', False)
        assert cost == {}

    def test_get_progress(self, harness) -> None:
        """ test the get_required and get_delivered functions that call _get_progress"""
        c = harness.plugin.colonisation
        build:dict = c.systems[0]['Builds'][1]
        progress:list = c.get_required([build])
        assert isinstance(progress, list)
        assert progress[0]['aluminium'] == 1377

        progress:list = c.get_delivered([build])
        assert isinstance(progress, list)
        assert progress[0]['foodcartridges'] == 8

    def test_primary_cost_by_order(self, harness) -> None:
        """ Test a system's first build is costed as primary without find_build() having flagged it """
        c = harness.plugin.colonisation
        builds:list = [{'Base Type': 'Pirate Outpost'}, {'Base Type': 'Pirate Outpost'}]

        required:list = c.get_required(builds)

        assert required[0]['steel'] == 6660
        assert required[1]['steel'] == 5588
        c.find_build(c.systems[0], {'Name': 'Nowhere'})
        assert 'Primary' not in c.systems[0]['Builds'][0]

    def test_find_or_create_progress(self, harness) -> None:
        """ Test progress find or create """
        c = harness.plugin.colonisation
        build:dict = c.systems[0]['Builds'][1]
        progress:list = c.find_or_create_progress(build['MarketID'])
        assert isinstance(progress, dict)
        assert progress['ConstructionProgress'] == 0.001194

        progress:list = c.find_or_create_progress(12345)
        assert isinstance(progress, dict)
        assert progress['MarketID'] == 12345
        assert progress['Required'] == {}

    def test_find_progress(self, harness) -> None:
        """ test the get_required and get_delivered functions that call _get_progress"""
        c = harness.plugin.colonisation
        build:dict = c.systems[0]['Builds'][1]

        progress:list = c.find_progress(build['MarketID'])
        assert isinstance(progress, dict)
        assert progress['ConstructionProgress'] == 0.001194

        progress:list = c.find_progress(build['ProjectID'])
        assert isinstance(progress, dict)
        assert progress['ConstructionProgress'] == 0.001194

    def test_update_progress(self, harness) -> None:
        """test updating progress with a colonisation contribution"""
        c = harness.plugin.colonisation
        mid:int = c.progress[0]['MarketID']
        data:dict = { "event":"ColonisationConstructionDepot", "ConstructionProgress":0.059446, "ConstructionComplete":False, "ConstructionFailed":False, "ResourcesRequired":[ { "Name":"$aluminium_name;", "Name_Localised":"Aluminium", "RequiredAmount":500, "ProvidedAmount":0, "Payment":3239 }, { "Name":"$ceramiccomposites_name;", "Name_Localised":"Ceramic Composites", "RequiredAmount":521, "ProvidedAmount":0, "Payment":724 }, { "Name":"$cmmcomposite_name;", "Name_Localised":"CMM Composite", "RequiredAmount":4508, "ProvidedAmount":0, "Payment":6788 }, { "Name":"$computercomponents_name;", "Name_Localised":"Computer Components", "RequiredAmount":62, "ProvidedAmount":0, "Payment":1112 }, { "Name":"$copper_name;", "Name_Localised":"Copper", "RequiredAmount":242, "ProvidedAmount":0, "Payment":1050 }, { "Name":"$foodcartridges_name;", "Name_Localised":"Food Cartridges", "RequiredAmount":94, "ProvidedAmount":0, "Payment":673 }, { "Name":"$fruitandvegetables_name;", "Name_Localised":"Fruit and Vegetables", "RequiredAmount":50, "ProvidedAmount":0, "Payment":865 }, { "Name":"$insulatingmembrane_name;", "Name_Localised":"Insulating Membrane", "RequiredAmount":347, "ProvidedAmount":0, "Payment":11788 }, { "Name":"$liquidoxygen_name;", "Name_Localised":"Liquid oxygen", "RequiredAmount":1792, "ProvidedAmount":1298, "Payment":2260 }, { "Name":"$medicaldiagnosticequipment_name;", "Name_Localised":"Medical Diagnostic Equipment", "RequiredAmount":13, "ProvidedAmount":0, "Payment":3609 }, { "Name":"$nonlethalweapons_name;", "Name_Localised":"Non-Lethal Weapons", "RequiredAmount":13, "ProvidedAmount":0, "Payment":2503 }, { "Name":"$polymers_name;", "Name_Localised":"Polymers", "RequiredAmount":521, "ProvidedAmount":0, "Payment":682 }, { "Name":"$powergenerators_name;", "Name_Localised":"Power Generators", "RequiredAmount":19, "ProvidedAmount":0, "Payment":3072 }, { "Name":"$semiconductors_name;", "Name_Localised":"Semiconductors", "RequiredAmount":68, "ProvidedAmount":0, "Payment":1526 }, { "Name":"$steel_name;", "Name_Localised":"Steel", "RequiredAmount":6660, "ProvidedAmount":0, "Payment":5057 }, { "Name":"$superconductors_name;", "Name_Localised":"Superconductors", "RequiredAmount":112, "ProvidedAmount":0, "Payment":7657 }, { "Name":"$titanium_name;", "Name_Localised":"Titanium", "RequiredAmount":5534, "ProvidedAmount":0, "Payment":5360 }, { "Name":"$water_name;", "Name_Localised":"Water", "RequiredAmount":741, "ProvidedAmount":0, "Payment":662 }, { "Name":"$waterpurifiers_name;", "Name_Localised":"Water Purifiers", "RequiredAmount":38, "ProvidedAmount":0, "Payment":849 } ] }
        c.update_progress(mid, data, True)

        assert c.progress[0]['ConstructionProgress'] == 0.059446

    def test_update_cargo(self, harness) -> None:
        """ Test _update_cargo """
        c = harness.plugin.colonisation
        assert len(c.cargo) == 0

        shutil.copy(Path(__file__).parent / "journal_config" / 'cargo_init.json',
                    Path(__file__).parent / "journal_folder" / "Cargo.json")

        harness.fire_event({"event": "Cargo", "Vessel": "Ship"})
        assert len(c.cargo) == 3

    def test_generate_buildid(self, harness) -> None:
        """ Generate an ID for a build """
        c = harness.plugin.colonisation
        id1 = c._generate_buildid(None)
        assert id1.startswith('x')
        id2 = c._generate_buildid(123)
        assert id2 == '&123'


class TestColonisationProgress:
    def test_progress(self, harness) -> None:
        """ Test the progress window initialization. """
        harness.load_events("colonisation_build_events.json")
        plugin = harness.plugin

        progress_window = plugin.ui.window_progress
        assert progress_window is not None
        progress_window.update_display()

        print(f"Progress window progress: {progress_window.progress}")
        assert len(progress_window.columns) == 4


    def test_no_builds_hides_frame(self, harness) -> None:
        """ With nothing tracked on first run, the whole progress frame hides, not one of its children """
        c = harness.plugin.colonisation
        window = progress.ProgressWindow(harness.plugin)
        with patch.object(c, 'get_tracked_builds', return_value=[]):
            window.create_frame(harness.parent, 0, 3)

        assert window.frame.winfo_manager() == ''


    def test_get_value_formats(self, harness) -> None:
        """Values should format as tonnes by default and loads when >1 load."""
        progress_window = harness.plugin.ui.window_progress
        c = harness.plugin.colonisation
        c.cargo_capacity = 100

        comm = progress.Commodity(c, 'steel', 250, 0)
        assert progress_window._get_value('Required', progress.ProgressUnits.QTY, comm) == '250t'
        assert progress_window._get_value('Required', progress.ProgressUnits.LOADS, comm) == '3L'

        one_load_or_less = progress.Commodity(c, 'water', 50, 0)
        assert progress_window._get_value('Required', progress.ProgressUnits.LOADS, one_load_or_less) == '50t'

    def test_get_totals_caps(self, harness) -> None:
        """Totals should not over-count cargo/carrier beyond remaining need."""
        progress_window = harness.plugin.ui.window_progress
        c = harness.plugin.colonisation

        tracked:list = c.get_tracked_builds()
        comms:list = progress_window._get_comms(tracked)
        steel_index = next((i for i, comm in enumerate(comms) if comm.comm == 'steel'), None)
        assert steel_index is not None
        print(f"Comms: {comms[steel_index]}")

        comms[steel_index].cargo = 100
        comms[steel_index].carrier = 1000
        comms[steel_index].buyorder = 3000

        totals = progress_window._get_totals(comms)
        assert totals.required == 6700
        assert totals.delivered == 1446
        assert totals.buyorder == 3000
        assert totals.cargo == 100
        assert totals.carrier == 1000
        assert totals.remaining == 5254
        assert totals.purchase == 5254

    def test_skip_row(self, harness) -> None:
        """Skip logic should respect view mode, never row count."""
        progress_window = harness.plugin.ui.window_progress
        c = harness.plugin.colonisation

        comm = progress.Commodity(c, 'steel', 10, 10)
        comm.remaining = 0
        comm.cargo = 0

        assert progress_window._skip_row(progress.ProgressView.FULL, comm, 0) is False
        assert progress_window._skip_row(progress.ProgressView.REDUCED, comm, 0) is True

        # Rows past max_rows are shown too now -- the scrollable frame handles overflow, not skipping
        progress_window.max_rows = 1
        long_list_comm = progress.Commodity(c, 'water', 10, 0)
        assert progress_window._skip_row(progress.ProgressView.FULL, long_list_comm, 2) is False

    def test_overlay_and_discord_text(self, harness) -> None:
        """Text output should be empty in NONE view and populated in FULL view."""
        progress_window = harness.plugin.ui.window_progress

        progress_window.view = progress.ProgressView.NONE
        assert progress_window.discord_text() == ''
        assert progress_window.overlay_text() == ''

        progress_window.view = progress.ProgressView.FULL
        discord_output = progress_window.discord_text()
        overlay_output = progress_window.overlay_text()

        assert len(discord_output) > 1000
        assert '```' in discord_output
        assert len(overlay_output) > 600
        assert progress.TAG_OVERLAY_HIGHLIGHT in overlay_output

    @pytest.mark.parametrize("enabled, cargo", [(True, 60), (False, 10)])
    def test_cargo_includes_others(self, harness, enabled, cargo) -> None:
        """ Other commanders' cargo counts only when sharing is enabled """
        c = harness.plugin.colonisation
        c.cargo = {'steel': 10}
        ships:list = [{'cmdr': 'A', 'cargo': {'steel': 30}}, {'cmdr': 'B', 'cargo': {'steel': 20, 'water': 5}}]

        with patch.object(c, 'ships', ships), patch.object(harness.plugin.state, 'colonisation_rc_ships', enabled):
            comm = progress.Commodity(c, 'steel', 1000, 0)

        assert comm.cargo == cargo
        assert comm.purchase == max(0, 1000 - cargo - comm.carrier)


class TestRCCargo:

    @pytest.fixture
    def rc(self, harness):
        from bgstally.ravencolonial import RavenColonial
        RavenColonial._instance = None
        c = harness.plugin.colonisation
        c.cmdr = 'Me'
        with patch.object(harness.plugin.state, 'colonisation_rc_ships', True), \
             patch.object(c, 'get_project_ids', return_value=['proj-1']), \
             patch.object(harness.plugin.request_manager, 'queue_request') as q:
            yield RavenColonial(c), q
        RavenColonial._instance = None

    def test_update_cargo_unchanged(self, harness, rc) -> None:
        """ Cargo is only published when it changes """
        r, q = rc
        state:dict = {'ShipName': 'Hauler', 'ShipType': 'type9', 'Cargo': {'steel': 10, 'tritium': 4}}
        r.update_cargo(state)
        r.update_cargo(state)

        assert q.call_count == 1
        assert q.call_args.kwargs['payload']['cargo'] == {'steel': 10}
        assert q.call_args.kwargs['payload']['name'] == 'Hauler'

    def test_update_cargo_disabled(self, harness, rc) -> None:
        """ Nothing is published without the opt-in """
        r, q = rc
        with patch.object(harness.plugin.state, 'colonisation_rc_ships', False):
            r.update_cargo({})

        assert q.call_count == 0

    def test_load_cargo_filters(self, harness, rc) -> None:
        """ Our own and stale ships are dropped """
        r, _ = rc
        now:str = datetime.now(timezone.utc).isoformat()
        old:str = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        resp = MagicMock()
        resp.json.return_value = [{'cmdr': 'me', 'time': now, 'cargo': {}}, {'cmdr': 'Old', 'time': old, 'cargo': {}},
                                  {'cmdr': 'Other', 'time': now, 'cargo': {'steel': 5}}]

        with patch.object(harness.plugin.ui, 'frame', MagicMock()):
            r._load_cargo_callback(True, resp, MagicMock())

        assert [s['cmdr'] for s in harness.plugin.colonisation.ships] == ['Other']

    def test_get_cargo_proximity(self, harness, rc) -> None:
        """ Ship cargo is only queried near a project or its carriers """
        r, q = rc
        c = harness.plugin.colonisation
        c.progress = [{'MarketID': 1, 'LinkedFCSystems': [222]}]

        with patch.object(c, 'get_tracked_builds', return_value=[{'SystemAddress': 111}]):
            c.system_id = 999
            r.get_cargo()
            assert q.call_count == 0

            for sys_id in (111, 222):
                c.system_id = sys_id
                r._cache.pop('ships_ts', None)
                r.get_cargo()
            assert q.call_count == 2

            c.system_id = 999
            r._cache.pop('ships_ts', None)
            r.get_cargo()
            assert q.call_count == 3

            r._cache['ships_near'] -= 301
            r._cache.pop('ships_ts', None)
            r.get_cargo()
            assert q.call_count == 3


class TestColonisationFullBuild:

    def test_claim(self, harness) -> None:
        """ Test claiming a system and deploying a beacon creates a new system entry and updates state. """
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation
        harness.play_sequence("claim", SHORT_DELAY)

    def test_visit(self, harness) -> None:
        """ Test visiting the colonisation ship. """
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation

        harness.play_sequence("claim", SHORT_DELAY)
        harness.play_sequence("visit_ship", SHORT_DELAY)

        assert len(c.systems[1]['Builds']) == 1
        assert c.systems[1]['Builds'][0]['BuildID'] == "&3963439106"
        assert len(c.progress) == 2

    def test_contribution(self, harness) -> None:
        """ Test visiting the colonisation ship. """
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation

        harness.play_sequence("claim", SHORT_DELAY)
        harness.play_sequence("visit_ship", SHORT_DELAY)
        harness.play_sequence("contribution", SHORT_DELAY)

        assert c.progress[-1]['ConstructionProgress'] == 0.059446
        assert c.progress[-1]['Delivered']['liquidoxygen'] == 1298

    def test_complete(self, harness) -> None:
        """ Test completing construction. """
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation

        harness.play_sequence("claim", SHORT_DELAY)
        harness.play_sequence("visit_ship", SHORT_DELAY)
        harness.play_sequence("contribution", SHORT_DELAY)
        harness.play_sequence("complete", SHORT_DELAY)

        assert c.progress[-1]['Required']['steel'] == 6660
        assert c.progress[-1]['Delivered']['steel'] == 6660
        assert c.progress[-1]['ConstructionProgress'] == 1.0
        assert c.progress[-1]['ConstructionComplete'] is True

    def test_visit_outpost(self, harness) -> None:
        """ Test visiting the completed outpost. """
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation

        harness.play_sequence("claim", SHORT_DELAY)
        harness.play_sequence("visit_ship", SHORT_DELAY)
        harness.play_sequence("contribution", SHORT_DELAY)
        harness.play_sequence("complete", SHORT_DELAY)
        harness.play_sequence("visit_outpost", SHORT_DELAY)

        assert c.systems[1]['Builds'][0]['BuildID'] == "&3963439106"
        assert c.systems[1]['Builds'][0]['MarketID'] == 4351826691
        assert c.systems[1]['Builds'][0]['State'] == BuildState.COMPLETE
        assert c.systems[1]['Builds'][0]['Name'] == 'Citroen Arsenal'

    @pytest.mark.manual_only
    def test_full_build_live(self, harness) -> None:
        """ Test the full build process live. """
        harness.set_requests_mode(True)
        harness.load_events("colonisation_build_events.json")
        c = harness.plugin.colonisation

        harness.play_sequence("claim", SHORT_DELAY)
        harness.play_sequence("visit_ship", SHORT_DELAY)
        harness.play_sequence("contribution", SHORT_DELAY)
        harness.play_sequence("complete", SHORT_DELAY)
        harness.play_sequence("visit_outpost", SHORT_DELAY)

        assert c.systems[1]['Builds'][0]['BuildID'] == "&3963439106"
        assert c.systems[1]['Builds'][0]['MarketID'] == 4351826691
        assert c.systems[1]['Builds'][0]['State'] == BuildState.COMPLETE
        assert c.systems[1]['Builds'][0]['Name'] == 'Citroen Arsenal'


class TestSpanshMarkets:
    """ Tests for the Spansh nearby markets lookup. """

    def test_spansh_market_rows(self, harness) -> None:
        """ Test a station search is requested for the English name and reduced to the best rows. """
        from bgstally.ravencolonial import Spansh
        found:dict = {}

        def station(name:str, dist:float, kind:str, supply:int, large:bool = True) -> dict:
            return {'system_name': name, 'name': name, 'distance': dist, 'distance_to_arrival': 100, 'has_large_pad': large,
                    'is_planetary': kind == 'S', 'type': 'Drake-Class Carrier' if kind == 'C' else 'Coriolis Starport',
                    'market': [{'commodity': 'Gold', 'supply': 1}, {'commodity': 'Agri-Medicines', 'supply': supply}]}

        def search(stations:list, minimum:int = 100) -> list:
            def fake_queue(url, method, callback = None, payload = None, **kwargs):
                response = MagicMock()
                response.json.return_value = {'results': stations}
                found['payload'] = payload
                if not callback: return
                callback(True, response, None)

            Spansh(harness.plugin).market_cache.clear()
            with patch.object(harness.plugin.request_manager, 'queue_request', side_effect=fake_queue):
                Spansh(harness.plugin).find_markets({'agriculturalmedicines': minimum}, 'Sol', lambda s, rows: found.update({s: rows}))
            return [r['station'] for r in found['agriculturalmedicines']]

        assert search([station('Surf', 0, 'S', 900), station('Orb', 0, 'O', 900)]) == ['Orb'] # Same system, orbital ranks first
        assert search([station('Surf', 0, 'S', 900), station('Orb', 5, 'O', 900)]) == ['Surf', 'Orb'] # Better type
        assert found['payload']['filters']['market'][0]['name'] == 'Agri-Medicines'
        assert search([station('Orb', 0, 'O', 900), station('Surf', 5, 'S', 900)]) == ['Orb'] # Worse type, not wanted
        assert search([station('Orb', 0, 'O', 150), station('Orb2', 5, 'O', 900)]) == ['Orb', 'Orb2'] # Meets the quantity
        assert search([station('Orb', 0, 'O', 900), station('Orb2', 5, 'O', 900)]) == ['Orb'] # Nothing better
        assert search([station('Surf', 0, 'S', 900), station('Surf2', 5, 'S', 900)]) == ['Surf'] # Surface only, second is farther
        assert search([station('Orb', 0, 'O', 900, False), station('Orb2', 5, 'O', 900)]) == ['Orb', 'Orb2'] # Large pads
        assert search([station('Car', 0, 'C', 900), station('Surf', 5, 'S', 900), station('Orb', 9, 'O', 900)]) == ['Car', 'Surf']

    def test_spansh_market_cache(self, harness) -> None:
        """ Test repeat searches are cached until the commander leaves the system. """
        from bgstally.ravencolonial import Spansh
        sp = Spansh(harness.plugin)
        sp.market_cache.clear()
        sent:list = []

        def fake_queue(url, method, callback = None, payload = None, **kwargs):
            sent.append(payload)
            response = MagicMock()
            response.json.return_value = {'results': []}
            if not callback: return
            callback(True, response, None)

        def search(minimum:int = 100) -> None:
            with patch.object(harness.plugin.request_manager, 'queue_request', side_effect=fake_queue):
                sp.find_markets({'agriculturalmedicines': minimum}, 'Sol', lambda s, rows: None)

        harness.plugin.colonisation.current_system = 'Sol'
        search(); search()
        assert len(sent) == 1
        search(200)
        assert len(sent) == 2 # A different amount needed is a different search
        harness.plugin.colonisation.current_system = 'Barnard\'s Star'
        search()
        assert len(sent) == 3

    def test_spansh_market_batch(self, harness) -> None:
        """ Test several commodities share one search and only unsettled ones are searched again. """
        from bgstally.ravencolonial import Spansh
        sp = Spansh(harness.plugin)
        sp.market_cache.clear()
        sent:list = []
        found:dict = {}
        stations:list = [{'system_name': f"S{i}", 'name': f"St{i}", 'distance': i, 'distance_to_arrival': 10, 'has_large_pad': False,
                          'is_planetary': False, 'type': 'Coriolis Starport',
                          'market': [{'commodity': 'Tritium', 'supply': 1000}, {'commodity': 'Agri-Medicines', 'supply': 1000}]}
                         for i in range(6)]

        def fake_queue(url, method, callback = None, payload = None, **kwargs):
            if not payload: return
            sent.append(payload['filters']['market'][0]['name'])
            response = MagicMock()
            response.json.return_value = {'results': stations if isinstance(sent[-1], list) else []}
            if not callback: return
            callback(True, response, None)

        wanted:dict = {'gold': 100, 'tritium': 100, 'platinum': 100, 'agriculturalmedicines': 100}
        with patch.object(harness.plugin.request_manager, 'queue_request', side_effect=fake_queue), \
             patch('bgstally.ravencolonial.SPANSH_BATCH_SIZE', 6):
            sp.find_markets(wanted, 'Sol', lambda s, rows: found.update({s: rows}))

        assert sent == [['Gold', 'Tritium', 'Platinum', 'Agri-Medicines'], 'Gold', 'Platinum'] # No rows in the shared page, so searched alone
        assert [r['station'] for r in found['tritium']] == ['St0']
        assert found['gold'] == [] and found['platinum'] == [] and 'agriculturalmedicines' in found

    def test_manual_build_popup(self, harness) -> None:
        """ Manual build modes prompt before adding an unknown site """
        c = harness.plugin.colonisation
        system:dict = c.systems[0]
        dock:dict = {'event': 'Docked', 'StationName': 'Orbital Construction Site: Popup Test', 'MarketID': 3999999999,
                     'StarSystem': system['StarSystem'], 'SystemAddress': system['SystemAddress']}
        count:int = len(system['Builds'])

        harness.plugin.state.ColonisationBuildMode.set('unknown')
        with patch.object(harness.plugin.ui.window_colonisation, 'new_build_dialog') as dialog:
            c.journal_entry('Cmdr', False, system['StarSystem'], None, dock, {})
            assert dialog.call_count == 1
            assert len(system['Builds']) == count

            c.confirm_build(system, dialog.call_args.args[1], dialog.call_args.args[2] | {'Layout': 'Vulcan'})
            assert len(system['Builds']) == count + 1
            assert system['Builds'][-1]['Base Type'] == 'Industrial Outpost'

            harness.plugin.state.ColonisationBuildMode.set('all')
            c.journal_entry('Cmdr', False, system['StarSystem'], None, dock, {})
            assert dialog.call_count == 1

        harness.plugin.state.ColonisationBuildMode.set('auto')
