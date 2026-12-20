# type: ignore[reportMemberAccess]
import json
import re
import time
from datetime import datetime, timedelta
from os import path
from os.path import join
from typing import TYPE_CHECKING

from config import config  # type: ignore

if TYPE_CHECKING:
    from bgstally.bgstally import BGSTally

from bgstally.constants import FOLDER_DATA, FOLDER_OTHER_DATA, BuildState, CommodityOrder, ProgressUnits, ProgressView
from bgstally.debug import Debug
from bgstally.ravencolonial import EDSM, RavenColonial, Spansh
from bgstally.utils import _, catch_exceptions

FILENAME = "colonisation.json"
BASE_TYPES_FILENAME = 'base_types.json'
BASE_COSTS_FILENAME = 'base_costs.json'
CARGO_FILENAME = 'Cargo.json'
MARKET_FILENAME = 'Market.json'
RE_IGNORE_PATTERN = r"(^\$|[A-Z0-9]{3}-[A-Z0-9]{3}$| \| [A-Z]{4}$)" # Pattern to ignore stations like carriers, scenarios, etc.

# Services we use for different types of import
BODY_SERVICE = EDSM()

class Colonisation:
    '''
    Manages colonisation data and events for Elite Dangerous colonisation

    The colonisation module is responsible for tracking systems, builds, and progress related to colonisation.
    This class handles all the data processing for colonisation:
      - the loading and saving of colonisation data
      - processing journal entries related to colonisation
      - managing systems and builds
      - tracking progress of builds
      - providing methods to retrieve and manipulate colonisation data

    It is used by windows/colonisation.py which enables the creation, modification, and display of colonisation plans and by
    windows/progress.py which displays the progress of builds and the resources required for colonisation.

    It also interacts with the Fleet Carrier module to track cargo and market data related to colonisation.

    Colonisation uses the following data files:
      - otherdata/colonisation.json: Stores the current state of colonisation data, including systems, builds, and progress.
    and the following readonly data files:
      - data/base_types.json: Contains definitions of base types for colonisation.
      - data/base_costs.json: Contains the updated base costs
      - data/commodity.csv: Contains the list of commodities and their categories.
      - data/colonisation_legend.txt and L10n/ localized legends: Contains text for the colonisation legend popup.
    '''
    def __init__(self, bgstally: 'BGSTally') -> None:
        self.bgstally:BGSTally = bgstally
        self.system_id:int|None = None
        self.current_system:str|None = None
        self.body:str|None = None
        self.station:str|None = None
        self.location:str|None = None # Orbital, Surface, etc.
        self.market_id:int|None = None
        self.docked:bool = False
        self.base_types:dict = {}  # Loaded from bases.json
        self.systems:list[dict] = []     # Systems with colonisation
        self.progress:list = []    # Construction progress data
        self.dirty:bool = False

        self.cargo:dict = {}       # Local store of our current cargo
        self._cargo_timer:str|None = None # Pending debounced cargo post
        self.market:dict = {}      # Local store of the current market data
        self.cargo_capacity:int = 784 # Default cargo capacity
        self.ships:list = []       # Other commanders' ships carrying cargo for our projects

        self.cmdr:str|None = None
        self.cmdr_fcs:set = set()  # Carriers RC links to this commander

        # Valid keys for colonisation.json entries. These help avoid sending unnecessary data to third parties or storing unnecessary data in the save file.
        self.system_keys:list = ['Name', 'StarSystem', 'SystemAddress', 'Claimed', 'Builds', 'Notes', 'Population', 'Economy', 'Security' 'RScync', 'Architect', 'Rev', 'Bodies', 'EDSMUpdated', 'Hidden', 'SpanshUpdated', 'RCSync', 'BuildSlots', 'RCCommander', 'RCOpen']
        self.build_keys:list = ['Name', 'Plan', 'State', 'Base Type', 'Body', 'BodyNum', 'MarketID', 'Track', 'StationEconomy', 'Layout', 'Location', 'BuildID', 'ProjectID', 'TotalCost', 'Readonly']
        self.system_keys:list = ['Name', 'StarSystem', 'SystemAddress', 'Claimed', 'Builds', 'Notes', 'Population', 'Economy', 'Security' 'RScync', 'Architect', 'Rev', 'Bodies', 'EDSMUpdated', 'Hidden', 'SpanshUpdated', 'RCSync', 'BuildSlots', 'RCCommander', 'RCOpen']
        self.build_keys:list = ['Name', 'Plan', 'State', 'Base Type', 'Body', 'BodyNum', 'MarketID', 'Track', 'StationEconomy', 'Layout', 'Location', 'BuildID', 'ProjectID', 'TotalCost', 'Readonly']
        self.progress_keys:list = ['MarketID', 'Updated', 'ConstructionProgress', 'ConstructionFailed', 'ConstructionComplete', 'ProjectID', 'Required', 'Delivered', 'LinkedFC', 'LinkedFCSystems']

        self.window_geometries:dict = {}

        # Load base commodities, types, costs, and saved data
        self._load_base_types()
        self._load()


    @catch_exceptions
    def _load_base_types(self) -> None:
        ''' Load base type definitions from bases.json '''

        base_costs_path:str = path.join(self.bgstally.plugin_dir, FOLDER_DATA, BASE_COSTS_FILENAME)
        with open(base_costs_path, 'r') as f:
            self.base_costs = json.load(f)
            Debug.logger.info(f"Loaded {len(self.base_costs)} base costs for colonisation")

        base_types_path:str = path.join(self.bgstally.plugin_dir, FOLDER_DATA, BASE_TYPES_FILENAME)
        with open(base_types_path, 'r') as f:
            self.base_types = json.load(f)
            Debug.logger.info(f"Loaded {len(self.base_types)} base types for colonisation")

        self.colonisation_commodities:set = self._extract_commodities(self.base_costs)

    def _extract_commodities(self, node:dict) -> set:
        ''' Get all the commodities from the base cost data '''
        found:set = set()
        for k, v in node.items():
            if isinstance(v, dict):
                found.update(self._extract_commodities(v))
                continue
            found.add(k)
        return found

    @catch_exceptions
    def journal_entry(self, cmdr, is_beta, sys, station, entry, state) -> None:
        '''
        Parse and process incoming journal entries
        This method is called by the bgstally plugin when a journal entry is received.
        '''
        if self.bgstally.state.enable_colonisation != True: return

        rc:RavenColonial = RavenColonial(self)
        system:dict|None = None
        b:dict|None = None

        if state.get('CargoCapacity', None) != None and state.get('CargoCapacity', 0) > 16 and state.get('CargoCapacity', 0) != self.cargo_capacity:
            self.cargo_capacity = state.get('CargoCapacity')

        if entry.get('StarSystem', None) != None: self.current_system = entry.get('StarSystem')
        if entry.get('SystemAddress', None) != None: self.system_id = int(entry.get('SystemAddress'))
        if entry.get('MarketID', None) != None: self.market_id = entry.get('MarketID')

        if entry.get('Type', None) != None: self.station = entry.get('Type', None)
        if entry.get('BodyType', None) == 'Station' and entry.get('Body', None) != None: self.station = entry.get('Body', None)
        if entry.get("StationName", None) != None: self.station = entry.get('StationName', None)

        if self.station != None:
            self.station = re.sub(r"^\$EXT_PANEL_ColonisationShip;", "System Colonisation Ship", f"{self.station}").strip()

        if cmdr != None and cmdr != self.cmdr: self.cmdr_fcs = set()
        if cmdr != None: self.cmdr = cmdr
        if self.current_system != None and self.current_system in entry.get('Body', entry.get('BodyName', ' ')): self.body = self.body_name(self.current_system, entry.get('Body', entry.get('BodyName', ' ')))

        if entry.get('StationType', '') == 'FleetCarrier' : self.station = 'FleetCarrier'

        #Debug.logger.debug(f"Event ({cmdr}): {entry.get('event')} -- SystemID: {self.system_id} Sys: {self.current_system} body: {self.body} station: {self.station} ({station}) market: {self.market_id}")

        match entry.get('event'):
            case 'StartUp': # Synthetic event.
                self._update_cargo(state)
                self._update_market(self.market_id)
                self._get_latest_progress()
                rc.load_cmdr_fcs()

                # Update systems with external data if required
                for system in self.systems:
                    if system.get('Hidden', False) == True or system.get('SystemAddress', 0) == 0: continue

                    if system.get('RCSync', False) == True:
                        rc.load_system(system.get('SystemAddress', 0), system.get('Rev', 0))

                    if system.get('Bodies', None) == None or system.get('Bodies', [{}])[0].get('parentId', -1) == -1: # In case we didn't get them for some reason
                        BODY_SERVICE.import_bodies(system.get('StarSystem', ''))

                    Spansh(self.bgstally).import_system(system.get('StarSystem', '')) # Update the system stats from Spansh/EDSM


            case 'Cargo' | 'CargoTransfer' | 'CarrierTradeOrder':
                self._update_cargo(state)
                self._get_latest_progress()

            case 'ColonisationContribution':
                self._update_cargo(state)
                if not self.current_system or not self.system_id or not self.market_id:
                    Debug.logger.warning(f"Invalid ColonisationContribution event: {entry}")
                    return

                system = self.find_system({'StarSystem' : self.current_system, 'SystemAddress': self.system_id})
                if system == None or system.get('Hidden', False) == True or system.get('RCSync', False) == False:
                    Debug.logger.warning(f"Ignoring ColonisationContribution event (system issues).")
                    return

                p:dict|None = self.find_progress(self.market_id)
                if p.get('ProjectID', None) == None:
                    return

                rc.record_contribution(p.get('ProjectID', 0), entry.get('Contributions', []))

                # Just in case we don't have the ProjectID on the build, add it now.
                b:dict|None = self.find_build(system, {'MarketID': self.market_id})
                if b != None and b.get('ProjectID', None) == None:
                    self.modify_build(system, b.get('BuildID', ''), {'ProjectID': p.get('ProjectID', None)})

            case 'ColonisationSystemClaim':
                if not self.current_system or not self.system_id:
                    Debug.logger.warning(f"Invalid ColonisationSystemClaim event: {entry}")
                    return
                Debug.logger.info(f"System claimed: {self.current_system}")
                system = self.find_or_create_system({'StarSystem': self.current_system,
                                                     'SystemAddress' : self.system_id})
                self.modify_system(system, {'StarSystem': self.current_system,
                                            'SystemAddress' : self.system_id,
                                            'Claimed' : entry.get('timestamp', datetime.now().isoformat()),
                                            'Architect' : self.cmdr
                                            })

            case 'ColonisationConstructionDepot':
                if not self.market_id:
                    Debug.logger.warning(f"Invalid ColonisationConstructionDepot event (no market): {entry}")
                    return

                system = self.find_system({'StarSystem': self.current_system, 'SystemAddress' : self.system_id})
                if system == None:
                    Debug.logger.warning(f"Invalid ColonisationConstructionDepot event (no system): {entry}")
                    return
                p:dict = self.find_or_create_progress(self.market_id)
                if p.get('ProjectID', None) != None and entry.get('ProjectID', None) == None:
                    entry['ProjectID'] = p.get('ProjectID', None)
                self.update_progress(self.market_id, entry)

                # Make sure the build is connnected to the project
                b:dict|None = self.find_build(system, {'MarketID': self.market_id})
                if b != None and b.get('ProjectID', None) == None and entry.get('ProjectID', None) != None:
                    self.modify_build(system, b.get('BuildID', ''), {'ProjectID': entry.get('ProjectID', None)})

                return

            case 'Docked':
                self._update_market(self.market_id)
                self._get_latest_progress()
                RavenColonial(self).get_cargo()
                self.docked = True
                system = self.find_system({'StarSystem' : self.current_system, 'SystemAddress': self.system_id})
                build_state:BuildState|None = None


                # Find and add system and build for construciton sites.
                # Colonisation ship is always the first build. Construction site can be any build
                if 'Colonisation Ship' in f"{self.station}" or 'Construction Site' in f"{self.station}":
                    Debug.logger.debug(f"Docked at construction site. Finding/creating system and build")
                    if system == None: system = self.find_or_create_system({'StarSystem': self.current_system, 'SystemAddress' : self.system_id})
                    site:dict = {'MarketID': self.market_id, 'Name': self.station, 'Body': self.body}
                    b = self.find_build(system, site)
                    mode:str = self.bgstally.state.ColonisationBuildMode.get()
                    if (mode == 'all' and (b == None or b.get('MarketID') != self.market_id)) or \
                        (mode == 'unknown' and b == None):
                        self.bgstally.ui.window_colonisation.new_build_dialog(system, b, site | {'Location': self.location})
                        return
                    if b == None: b = self.add_build(system, site)
                    build_state = BuildState.PROGRESS
                # Complete station so find it and add/update as appropriate.
                elif system != None and self.station not in ['FleetCarrier', 'SquadronCarrier'] and re.search(RE_IGNORE_PATTERN, f"{self.station}") == None :
                    Debug.logger.debug(f"Docked at site. Finding/creating system and build {self.market_id} {self.station}")
                    b = self.find_or_create_build(system, {'MarketID': self.market_id, 'Name': self.station, 'Body': self.body})
                    build_state = BuildState.COMPLETE

                # If this isn't a colonisation ship or a system we're building, or it's a carrier, scenario, etc. then ignore it.
                if system == None or b == None:
                    return

                # Update the system details
                if system.get('Name', None) == None: system['Name'] = self.current_system

                # Update the build details
                data:dict = {}
                if self.station != None and b.get('Name', None) != self.station: data['Name'] = self.station
                if b['State'] != build_state: data['State'] = build_state
                if self.market_id != None and b.get('MarketID', None) != self.market_id: data['MarketID'] = self.market_id
                if b.get('BuildID', None) == None: data['BuildID'] = self._generate_buildid(data.get('MarketID', b.get('MarketID', self.market_id)))
                if self.body != None and b.get('Body', None) != self.body: data['Body'] = self.body
                if self.location != None and b.get('Location', None) != self.location: data['Location'] = self.location
                if build_state == BuildState.PROGRESS and b.get('Track') != (build_state != BuildState.COMPLETE): data['Track'] = True
                if data != {}:
                    Debug.logger.debug(f"Docked updating build {b.get('Name', None)} {self.station} in system {self.current_system} build: {b} data: {data}")
                    self.modify_build(system, b.get('BuildID', data.get('BuildID', '')), data)

            case 'Market'|'MarketBuy'|'MarketSell':
                self._update_market(self.market_id)
                self._update_cargo(state)

            case 'Location':
                RavenColonial(self).get_cargo()

            case 'SupercruiseEntry' | 'FSDJump':
                self.market = {}
                self.body = None
                self.station = None
                self.location = None
                self.market_id = None

            case 'SupercruiseDestinationDrop':
                self.location = 'Orbital'
                return

            case 'ApproachBody':
                self.location = 'Surface'
                return

            case 'SupercruiseExit' | 'ApproachSettlement':
                rc.get_cargo()
                # If we don't have this system in our list, we don't care about it.
                system:dict|None = self.find_system({'StarSystem' : self.current_system, 'SystemAddress': self.system_id})
                if system == None:
                    return

                if entry.get('event') == 'ApproachSettlement':
                    if self.station == None and entry.get("Name", None): self.station = entry.get('Name', None)
                    self.location = 'Surface'

                self._get_latest_progress()

                # If it's a construction site, carrier or other non-standard location we ignore it at least til we dock.
                # @TODO: Test removing this (apart from the RE_IGNORE_PATTERN), it's unnecessary
                if self.station == None or re.search(RE_IGNORE_PATTERN, self.station): #or 'Construction Site' in self.station or 'System Colonisation Ship' in self.station:
                    return

                # It's in a system we're building in, so we should find or create it.
                Debug.logger.debug(f"Approached site, finding build {self.market_id} {self.station} {self.body}")
                b = self.find_or_create_build(system, {'MarketID': self.market_id,
                                                           'Name': self.station,
                                                           'Body': self.body})
                data:dict = {} # Build update dict. Only update things that need to be changed.
                if 'Construction Site' in self.station or 'System Colonisation Ship' in self.station:
                    if b.get('State', None) not in [BuildState.PROGRESS, BuildState.COMPLETE]: data['State'] = BuildState.PROGRESS
                else:
                    if b.get('State', None) != BuildState.COMPLETE: data['State'] = BuildState.COMPLETE
                    if b.get('Track', False) == True: data['Track'] = False

                if self.market_id != None and b.get('MarketID', None) != self.market_id: data['MarketID'] = self.market_id
                if self.station != None and b.get('Name', None) != self.station: data['Name'] = self.station
                if b.get('BuildID', None) == None: data['BuildID'] = self._generate_buildid(data.get('MarketID', b.get('MarketID', self.market_id)))
                if self.body != None and b.get('Body', None) != self.body: data['Body'] = self.body
                if self.location != None and b.get('Location', None) != self.location: data['Location'] = self.location
                if data != {}:
                    self.modify_build(system, b.get('BuildID', data.get('BuildID', '')), data)
                    self.dirty = True

            case 'Undocked':
                self.market = {}
                self.station = None
                self.market_id = None
                self.body = None
                self.docked = False
                rc.get_cargo()

        self.bgstally.ui.window_progress.update_display()
        # Save immediately to ensure we don't lose any data
        if self.dirty == True:
            self.save(entry.get('event'))


    @catch_exceptions
    def body_name(self, sysname:str, body:str) -> str|None:
        """ Get the body name without the system prefix or ring suffix"""

        if body == None or body == '': return
        body = body.replace(sysname + ' ', '').strip()
        body = re.sub(r"( [A-Z]){0,1} Ring$", "", body)
        if body == sysname: return 'A'
        return body


    @catch_exceptions
    def get_base_type(self, type_name:str) -> dict:
        ''' Return the details of a particular type of base '''
        if type_name == None or type_name == '': return {}

        # By Type
        if self.base_types.get(type_name, None) != None:
            return self.base_types.get(type_name, {})

        # By layout
        for bt in self.base_types.values():
            if type_name in bt.get('Layouts', '').split(', '):
                return bt

        return {}


    @catch_exceptions
    def get_base_types(self, category:str = 'Any') -> list[str]:
        ''' Get a list of base type names '''
        match category:
            case 'Any' | 'All':
                return sorted(list(self.base_types.keys()))
            case 'Initial' | 'Starports': # Just the inital build starports
                return sorted([base_type for base_type in self.base_types if self.base_types[base_type].get('Category') in ['Starport', 'Outpost']])
            case 'Ports': # Ports that have the multiple cost penalty
                return sorted([base_type for base_type in self.base_types if self.base_types[base_type].get('Category') in ['Starport', 'Planetary Port']])
            case _:
                # Category (Settlement, Outpost, etc)
                return sorted([base_type for base_type in self.base_types if self.base_types[base_type].get('Category') == category])


    @catch_exceptions
    def get_base_layouts(self, category:str = 'All') -> list[str]:
        ''' Get a list of base layout names '''
        layouts:list = []

        if category in self.base_types.keys():
            return list(self.base_types[category]['Layouts'].split(', '))

        for type in self.get_base_types(category):
            if type in self.base_types.keys():
                layouts.extend(self.base_types[type]['Layouts'].split(', '))

        return list(set(layouts))  # Remove duplicates just in case


    def get_all_systems(self) -> list[dict]:
        ''' Get all systems being monitored/planned for colonisation '''
        return self.systems


    @catch_exceptions
    def get_system(self, key:str, value) -> dict | None:
        ''' Get a system by any attribute '''
        for i, system in enumerate(self.get_all_systems()):
            if system.get(key) != None and system.get(key) == value:
                return system
        return


    @catch_exceptions
    def get_system_tracking(self, system:dict) -> str:
        ''' Get the tracking status of a system (All, Partial or None) '''
        status:str = 'All'
        any:bool = False
        for b in system['Builds']:
            if b.get('Track', False) == True:
                any = True
            else:
                status = 'Partial'

        if any == False:
            return 'None'

        return status

    @catch_exceptions
    def find_system(self, data:dict) -> dict|None:
        ''' Find a system by address, system name, or plan name '''
        system:dict|None = None
        for m in ['SystemAddress', 'StarSystem', 'Name']:
            if data.get(m, None) != None:
                for i, system in enumerate(self.get_all_systems()):
                    if system.get(m) != None and system.get(m) == data.get(m):
                        return system
        return None


    @catch_exceptions
    def find_or_create_system(self, data:dict) -> dict:
        ''' Find a system by name or plan, or create it if it doesn't exist '''
        system:dict|None = self.find_system(data)
        if system == None:
            return self.add_system(data, False, self.bgstally.state.colonisation_rc_sync)

        return system

    @catch_exceptions
    def add_system(self, data:dict, prepop:bool = False, rcsync:bool = False) -> dict:
        ''' Add a new system for colonisation planning '''

        if data.get('StarSystem', None) == None and data.get('Name', None) == None:
            Debug.logger.warning(f"Cannot add system - no name or system: {data}")
            return {}

        existing:dict|None = self.find_system({'StarSystem': data['StarSystem']}) if data.get('StarSystem') else None
        if existing != None:
            Debug.logger.info(f"System {data['StarSystem']} already has a plan: {existing.get('Name')}")
            return existing

        # Create new system
        if data.get('Name', None) == None: data['Name'] = data.get('StarSystem', '')
        if data.get('Builds', None) == None: data['Builds'] = []
        self.systems.append(data)
        if rcsync == True and data.get('StarSystem', "") != "":
            RavenColonial(self).upsert_system(data)
            # Get the list of projects and initialize them!
            data['RCSync'] = True

        # If we have a system address, we get the bodies and maybe stations
        if rcsync == False and data.get('StarSystem', "") != "":
            BODY_SERVICE.import_bodies(data.get('StarSystem', ''))
            if prepop == True: Spansh(self.bgstally).import_stations(data.get('StarSystem', ''))
            Spansh(self.bgstally).import_system(data.get('StarSystem', ''))

        self.save('Add system')
        return data

    @catch_exceptions
    def modify_system(self, system, data:dict) -> None:
        ''' Update a system for colonisation planning '''

        if isinstance(system, int): system = self.systems[system]
        #Debug.logger.debug(f"modify_system: {system.get('StarSystem')} {data}")
        if system == None:
            Debug.logger.warning(f"Cannot update system, not found: {system}")
            return

        changed:dict = {}
        # If they change which star system, we need to clear the system address
        if data.get('StarSystem', None) != None and data.get('StarSystem', None) != system.get('StarSystem'):
            system['SystemAddress'] = None
            system['StarSystem'] = data.get('StarSystem')
            changed['SystemAddress'] = None
            changed['StarSystem'] = data.get('StarSystem')

        for k, v in data.items():
            if k not in self.system_keys or system.get(k, None) == v: continue
            system[k] = v
            changed[k] = v

        # If we are hiding the system, stop tracking all builds
        if system.get('Hidden', False) == True:
            self.bgstally.ui.window_progress.update_display()
            self.save('Modify system, hidden')
            return

        # If we have a system name and no bodies get them from EDSM
        if system.get('StarSystem') != None and system.get('Bodies', None) == None:
            BODY_SERVICE.import_bodies(system.get('StarSystem', ''))

        if changed == {}:
            return

        # Add the system to RC if the flag has switched from false to true
        if system.get('RCSync', False) == True:
            Debug.logger.debug(f"Updating system in RC {system.get('StarSystem')} {changed}")
            RavenColonial(self).upsert_system(system)

        self.save(f"Modify system {changed}")
        self.bgstally.ui.window_colonisation.update_display()


    @catch_exceptions
    def get_body(self, system:dict, body:str|int) -> dict|None:
        ''' Get a body by name or id from a system '''
        for b in system.get('Bodies', []):
            # EDSM uses bodyId & name
            if isinstance(body, str) and body == self.body_name(system['StarSystem'], b.get('name', '')):
                return b
            if isinstance(body, int) and body == b.get('bodyId', None):
                return b
        return None


    @catch_exceptions
    def get_bodies(self, system:dict, bt:str = 'All') -> list:
        ''' Return a list of bodies in the system filtered by type if required '''
        bodies:list = []
        for b in system.get('Bodies', []):
            name:str|None = self.body_name(system['StarSystem'], b.get('name', ''))
            match bt:
                case 'Surface':
                    if b.get('isLandable', False) == True:
                        bodies.append(name)
                case _:
                    bodies.append(name)

        return bodies


    @catch_exceptions
    def remove_system(self, sysnum:int) -> None:
        ''' Delete a system '''
        systems = self.get_all_systems() # It's a sorted list, index isn't reliable unless sorted!
        del systems[sysnum]
        self.save('System removed')


    @catch_exceptions
    def get_build_state(self, build:dict) -> BuildState:
        ''' Get the state of a build from either the build or the progress data '''
        if build.get('State', None) == BuildState.COMPLETE or build.get('MarketID', None) == None:
            return build.get('State', BuildState.PLANNED)

        # If we have a progress entry, use that
        for p in self.progress:
            #if p.get('MarketID') == build.get('MarketID') and p.get('ConstructionComplete', False) == True:
            #        return BuildState.COMPLETE
            if p.get('MarketID') == build.get('MarketID'):
                return BuildState.PROGRESS

        # Otherwise, use the state of the build
        return build.get('State', BuildState.PLANNED)


    @catch_exceptions
    def get_tracked_builds(self) -> list[dict]:
        ''' Get all builds that are being tracked '''
        tracked:list = []
        for system in self.get_all_systems():
            if system.get('Hidden', False) == True:
                continue
            for i, build in enumerate(self.get_system_builds(system)):
                if build.get("Track", False) == True and self.get_build_state(build) != BuildState.COMPLETE:
                    b:dict = build.copy()
                    b['Plan'] = system.get('Name', '')
                    b['StarSystem'] = system.get('StarSystem', '')
                    b['SystemAddress'] = system.get('SystemAddress', 0)
                    b['Primary'] = (i==0)
                    tracked.append(b)

        return tracked


    def get_system_builds(self, system:dict) -> list[dict]:
        ''' Get all builds for a system '''
        return system.get('Builds', [])


    @catch_exceptions
    def find_build_any(self, data:dict) -> list:
        ''' Find a build in any system and return the system and build '''
        for system in self.get_all_systems():
            build:dict|None = self.find_build(system, data)
            if build != None: return [system, build]
        return [None, None]


    @catch_exceptions
    def find_build(self, system:dict, data:dict) -> dict|None:
        '''
        Get a build by a range and/or combination of attributes.
        Name, BuildID or Marketid are preferred but we use fuzzy matching for weird fdev cases
        '''
        builds:list = self.get_system_builds(system)

        #Debug.logger.debug(f"Finding build in {system.get('StarSystem')} {data} Builds: {builds}")
        if data.get('Name', '') == '' or data.get('Name', '') == ' ': data['Name'] = None

        # Colonisation ship must be build 0
        if data.get('Name', None) != None and 'System Colonisation Ship' in data.get('Name', '') and len(builds) > 0:
            return builds[0]

        # An existing/known build?
        for m in ['BuildID', 'MarketID']:
            if data.get(m, None) != None:
                for build in builds:
                    if build.get(m, None) == data.get(m, None):
                        return build
        # Match on site name stripping out the construction/colonisation stuff.
        if data.get('Name', None) != None:
            dn:str = re.sub(r"(\w+ Construction Site:|\$EXT_PANEL_ColonisationShip;|System Colonisation Ship) ", "", data.get('Name', '')).lower()
            for build in builds:
                if not build.get('Name', None): continue
                bn:str = re.sub(r"(\w+ Construction Site:|\$EXT_PANEL_ColonisationShip;|System Colonisation Ship) ", "", build.get('Name', '')).lower()
                if bn and dn and bn == dn:
                    return build

        # Match on name if we can.
        loc:str = ''
        building:bool = False
        if data.get('Name', None) != None and 'Construction Site' in data.get('Name', ''):
            building:bool = True
            loc = re.sub(r" Construction Site:.*$", "", data.get('Name', ''))
            if loc == 'Planetary': loc = 'Surface'

        # Do some fuzzy matching on similarity, body, etc. for things that may have changed while we were away.
        blist:list = sorted(builds[1:], key=lambda item: item.get('State', ''), reverse=True)
        for build in blist:
            if (data.get('BuildID', None) != None and build.get('BuildID', None) != None) or \
                (data.get('MarketID', None) != None and build.get('MarketID', None) != None): continue # We checked these above, no match then skip it.
            state:str|None = build.get('State', None)
            location:str|None = build.get('Location', None)
            if location == None and build.get('Base Type', None) != None:
                bt:dict = self.get_base_type(build.get('Base Type', ''))
                location = bt.get('Location', None)
            body:str|None = None
            if isinstance(build.get('Body', build.get('BodyNum', None)), str):
                body = build.get('Body', build.get('BodyNum', '')).lower()
            market:int|None = build.get('MarketID', None)

            # A build that was planned but is now a construction site or progress but we've never been there
            dbody:str|None = None
            if isinstance(data.get('Body', data.get('BodyNum', None)), str):
                dbody = data.get('Body', data.get('BodyNum', '')).lower()

            if state in (BuildState.PLANNED, BuildState.PROGRESS) and market == None and location == loc and body == dbody:
                Debug.logger.debug(f"Matched planned build {data['Body']} {build.get('State', None)} {loc} Build: {build}")
                return build

            # A build that was in progress but now has a new name (completed or renamed)
            if state == BuildState.PROGRESS and body == dbody and \
                (len(builds) == 1 or f"Construction Site: {data.get('Name', '')}" in build.get('Name', '')):
                Debug.logger.debug(f"Matched construction {build.get('Body')} {build.get('State', None)} {build.get('Location', '')} Build: {build}")
                return build

            # A completed but previously unvisited build.
            if state == BuildState.COMPLETE and building == False and market == None and location == loc and \
                body != None and body == dbody:
                Debug.logger.debug(f"Matched completed on {build.get('Body')} {build.get('State', None)} {build.get('Location', '')} Build: {build}")
                return build

        if len(builds) == 0:
            return None

        # Primary port. We completed it but don't know its new name or marketid
        if builds[0].get('State', None) == BuildState.COMPLETE and builds[0].get('MarketID', None) == None and \
            builds[0].get('Body', str(builds[0].get('BodyNum', 'Unknown'))) != None and \
            data.get('Body', data.get('BodyNum', '')) != None and \
            builds[0].get('Body', str(builds[0].get('BodyNum', 'Unknown'))).lower() == str(data.get('Body', data.get('BodyNum', ''))).lower():
            Debug.logger.debug(f"Matched completed primary port {data.get('Name', None)} {data.get('Body', data.get('BodyNum', '')).lower()}")
            return builds[0]

        return None


    @catch_exceptions
    def find_or_create_build(self, system:dict, data:dict) -> dict:
        ''' Find a build by marketid or name, or create it if it doesn't exist '''
        build:dict|None = self.find_build(system, data)
        if build != None:
            Debug.logger.debug(f"Build found: {build}")
            return build

        return self.add_build(system, data)


    @catch_exceptions
    def confirm_build(self, system:dict, build:dict|None, data:dict) -> None:
        ''' Create or link a build for a site the user confirmed in the new build dialog '''
        data |= {'State': BuildState.PROGRESS, 'Track': True}
        if build == None:
            self.add_build(system, data)
            return

        self.modify_build(system, build.get('BuildID', ''), data)


    @catch_exceptions
    def add_build(self, system:int|dict, data:dict, silent:bool = False) -> dict:
        ''' Add a new build to a system '''

        # Yea this is terrible but it works for now.
        if isinstance(system, int): system = self.systems[system]

        Debug.logger.info(f"Adding build {data.get('Name')} {data}")

        if data.get('State', None) == None: data['State'] = BuildState.PLANNED
        if data.get('Name', None) == None: data['Name'] = ""
        if data.get('BuildID', None) == None: data['BuildID'] = self._generate_buildid(data.get('MarketID', None))

        # If we have a body name or id set the corresponding value.
        body:dict|None = self.get_body(system, data.get('BodyNum', data.get('Body', '')))
        if body != None:
            data['Body'] = self.body_name(system.get('StarSystem', ''), body.get('name', ''))
            data['BodyNum'] = body.get('bodyId', None)

        if data.get('Base Type', '') == '' and data.get('Layout', None) != None:
            bt:dict = self.get_base_type(data.get('Layout', ''))
            data['Base Type'] = bt.get('Type', '')

        if data.get('Row', None) != None:
            row:int = data.get('Row', -1)
            del data['Row']
            system['Builds'].insert(row, data)
        else:
            system['Builds'].append(data)

        # Update RC if appropriate and we have enough data about the system.
        if silent == False and system.get('RCSync', False) == True and system.get('SystemAddress', None) != None and \
            data.get('Layout', None) != None and data.get('BodyNum', None) != None:
            RavenColonial(self).upsert_site(system, data)

        self.save('Build added')
        self.bgstally.ui.window_colonisation.update_display()

        return data


    @catch_exceptions
    def move_build(self, system, row:int, new_row:int) -> None:
        ''' Move a build to a new position in the list '''
        if isinstance(system, int): system = self.systems[system]

        if row < 0 or row >= len(system['Builds']) or new_row < 0 or new_row >= len(system['Builds']):
            Debug.logger.warning(f"Cannot move build - invalid build index: {row} to {new_row}")
            return

        build:dict = system['Builds'].pop(row)
        system['Builds'].insert(new_row, build)

        if system.get('RCSync', False) == True and system.get('SystemAddress', None) != None:
            RavenColonial(self).update_build_order(system)

        self.save('Build moved')
        self.bgstally.ui.window_colonisation.update_display()


    @catch_exceptions
    def remove_build(self, system:dict|int, ind:int|str, silent:bool = False, delproj:bool = False) -> None:
        ''' Remove a build from a system '''
        if isinstance(system, int): system = dict(self.systems[system])

        if system == None:
            Debug.logger.warning(f"Cannot remove build without system")
            return

        # Support BuildID as well as index
        if isinstance(ind, str):
            ind = next((i for i, b in enumerate(system.get('Builds', [])) if b.get('BuildID') == ind), ind)

        if isinstance(ind, str) or not 0 <= ind < len(system['Builds']):
            Debug.logger.warning(f"Cannot remove build, invalid index: {ind}")
            return

        if silent == False and system.get('RCSync', False) == True:
            RavenColonial(self).remove_site(system, ind)

        build:dict = system['Builds'][ind]
        pid:str|None = self.get_project_id(build)
        if delproj and not silent and pid and self.get_build_state(build) == BuildState.PROGRESS:
            RavenColonial(self).delete_project(pid, system)

        system['Builds'].pop(ind)

        self.save('Build removed')
        self.bgstally.ui.window_colonisation.update_display()


    @catch_exceptions
    def set_base_type(self, system:dict, buildid:str|int, type:str) -> None:
        """ Set/update the type of a given base using type or layout """

        data:dict = {'Base Type' : '', 'Layout' : '', 'Location': '' }
        if type != ' ':
            bt:dict = self.get_base_type(type)
            data = {'Base Type' : bt['Type'], 'Location': bt['Location'] }
            layouts:list = self.get_base_layouts(bt['Type'])
            if len(layouts) == 1: data['Layout'] = layouts[0]
            if type in layouts: data['Layout'] = type

        build:dict|None = system['Builds'][buildid] if isinstance(buildid, int) and buildid < len(system['Builds']) else self.find_build(system, {'BuildID' : buildid})
        if build == None:
            data['State'] = BuildState.PLANNED
            self.add_build(system, data)
            return

        self.modify_build(system, build.get('BuildID', ''), data)


    @catch_exceptions
    def modify_build(self, system:dict|int, buildid:str|int, data:dict, silent:bool = False) -> None:
        ''' Modify a build in a system '''
        build:dict|None = None

        if isinstance(system, int): system = self.systems[system]
        if isinstance(buildid, int): build = system['Builds'][buildid]
        if build == None: build = self.find_build(system, {'BuildID' : buildid})
        if build == None:
            Debug.logger.error(f"modify_build called for non-existent build: {buildid}")
            return

        # Fix up known FDev oddities
        if data.get('Name', None) != None:
            data['Name'] = data.get('Name', '').replace('$EXT_PANEL_ColonisationShip;', 'System Colonisation Ship:')

        # If we have a body name or id set the corresponding value.
        body:dict|None = self.get_body(system, data.get('BodyNum', data.get('Body', 'Unknown')))
        if body == None: body = self.get_body(system, build.get('BodyNum', build.get('Body', 'Unknown')))
        if body != None:
            data['Body'] = self.body_name(system['StarSystem'], body.get('name', ''))
            data['BodyNum'] = body.get('bodyId', None)

        # If the base type isn't set, try to get it from the layout
        if data.get('Base Type', '') == '' and data.get('Layout', '') != '':
            bt:dict = self.get_base_type(data.get('Layout', ''))
            data['Base Type'] = bt.get('Type', '')

        # If the Base type is set but the location isn't set it from the base type
        if data.get('Base Type', '') != '' and data.get('Location', '') == '':
            bt:dict = self.get_base_type(data.get('Base Type', ''))
            data['Location'] = bt.get('Location', '')

        changed:dict = {}
        for k, v in data.items():
            if k not in self.build_keys: continue

            if build.get(k, '') != v and build.get(k, ' ') != v:
                build[k] = v.strip() if isinstance(v, str) else v
                changed[k] = v.strip() if isinstance(v, str) else v

        # Send our updates back to RavenColonial if we're tracking this system and have the details required
        if silent == False and changed != {} and \
            system.get('RCSync', False) == True and system.get('SystemAddress', None) != None and \
            build.get('Layout', None) != None and build.get('BodyNum', None) != None:
            RavenColonial(self).upsert_site(system, build)
            for p in self.progress:
                if p.get('ProjectID', None) != None and p.get('MarketID', None) == build.get('MarketID'):
                    RavenColonial(self).upsert_project(system, build, p)

        if changed != {}:
            self.save(f"Build modified {changed}")
            self.bgstally.ui.window_colonisation.update_display()
            self.bgstally.ui.window_progress.update_display()


    @catch_exceptions
    def try_complete_build(self, market_id:int) -> bool:
        ''' If a build has been completed but isn't yet marked as such do so and clear the
            tracking, construction name and construction marketid '''

        Debug.logger.debug(f"Trying complete build {market_id}")
        [system, build] = self.find_build_any({'MarketID' : market_id})

        # Not found or already completed there's nothing to do.
        if build == None or build.get('State') == BuildState.COMPLETE:
            return False

        Debug.logger.info(f"Completing build {build.get('Name', '')} {market_id}")

        # Complete the project in RC but only if we're sure construction is complete.
        p:dict|None = self.find_progress(market_id)
        if p.get('ProjectID', None) != None and p.get('ConstructionComplete', False) == True:
            RavenColonial(self).complete_project(p.get('ProjectID', 0))

        # If we get here, the build is (newly) complete.
        # Since on completion the colonisation ship is removed/goes inactive and a new station is created
        # we need to clear some fields.
        name = None if 'System Colonisation Ship' in build.get('Name', '') else build.get('Name', None)
        data:dict = {
            'State': BuildState.COMPLETE,
            'Track': False,
            'Readonly': True,
            'Name': re.sub(r"(\w+ Construction Site:|\$EXT_PANEL_ColonisationShip;|System Colonisation Ship) ", "", build.get('Name', '')),
            'MarketID': build.get('MarketID', None)
        }

        # These change for initial colonisation
        if 'System Colonisation Ship' in build.get('Name', ''):
            data['MarketID'] = None
            data['Name'] = None

        self.modify_build(system, build.get('BuildID', ''), data)
        return True


    @catch_exceptions
    def get_commodity_list(self, order:CommodityOrder = CommodityOrder.ALPHA, qty:dict = {}) -> list:
        ''' Return an ordered list of commodities that can ever be required for a build '''
        commodities:dict = {k: v for k, v in self.bgstally.ui.commodities.items() if k in self.colonisation_commodities}

        match order:
            case CommodityOrder.QUANTITY:
               ordered:list = list(k for k, v in sorted(qty.items(), key=lambda item: item[1], reverse=True))
               return ordered + list(set(commodities.keys()) - set(ordered)) # Order plus zeroes at the end
            case CommodityOrder.CATEGORY:
                return list(k for k, v in sorted(commodities.items(), key=lambda item: (item[1]['Category'], item[1]['Name'].lower())))
            case _:
                return list(k for k, v in sorted(commodities.items(), key=lambda item: item[1]['Name'].lower()))


    @catch_exceptions
    def get_commodity(self, symbol:str, which:str='name') -> str:
        ''' Return a localised commodity name or category '''
        # In case we're searching by the $..._name; format
        if "_name;" in symbol: symbol = re.sub(r"\$(.*)_name;$", r"\1", symbol)

        if symbol in self.bgstally.ui.commodities:
            return self.bgstally.ui.commodities[symbol].get(which.title(), symbol)

        return 'Unknown'


    def _get_cost(self, type:dict, primary:bool = False) -> dict:
        ''' Get the commodity amounts for a build '''
        bt:dict = self.base_types.get(type, {})
        costs:dict = self.base_costs
        cat:str = bt.get('Category', '')
        if cat not in costs:
            Debug.logger.warning(f"Unknown category {cat} for base type {type}")
            return {}

        sub:str = ''
        match cat:
            case "Starport" | "Outpost":
                sub = "Dodecahedron" if bt.get("Type") == "Dodecahedron Starport" else str(bt.get("Tier"))
                if sub in costs[cat]:
                    return costs[cat][sub]["Primary" if primary else "Secondary"]
            case "Planetary Outpost" | "Planetary Port":
                return costs[cat]
            case "Settlement":
                # Costs are now a direct mulitiplier of the size.
                sizes:list = ["", "Small", "Medium", "Large"]
                sub = bt.get("Facility Economy", "Unknown")
                if sub in costs[cat]:
                    return {comm : cost * sizes.index(bt.get("Building Type")) for comm, cost in costs[cat][sub].items()}
            case _:
                for s in ('Type (Listed as/under)', 'Facility Economy'):
                    sub = bt.get(s, "Unknown")
                    if sub in costs[cat]:
                        return costs[cat][sub]

        Debug.logger.error(f"Base costs not found for {type}: {bt.get('Category', '')} {sub}")
        return {}

    def _get_materials(self, builds:list[dict], type:str) -> list[dict]:
        ''' Internal function to get materials for a build project '''
        prog:list = []
        found:int = 0
        for i, b in enumerate(builds):
            res:dict = {}
            # See if we have actual data
            if b.get('MarketID') != None:
                for p in self.progress:
                    if p.get('MarketID') == b.get('MarketID') and p.get('ConstructionComplete', False) == False and p.get('ConstructionFailed', False) != True:
                        res = p.get(type, {})
                        break
            if res == {} and type != 'Delivered' and b.get('Base Type', '') != '':
                # Tracked build copies carry the flag, a system's own build list is in order
                res = self._get_cost(b.get('Base Type', ''), b.get('Primary', i == 0))
            found += 1
            prog.append(res)

        # Add an 'All' total at the end of the list if there's more than one build found.
        if found > 1:
            total:dict = {}
            for res in prog:
                for c, v in res.items():
                    if c not in total: total[c] = 0
                    total[c] += v
            prog.append(total)

        return prog


    def get_required(self, builds:list[dict]) -> list:
        ''' Return the commodities required for the builds listed '''
        return self._get_materials(builds, 'Required')


    def get_delivered(self, builds:list[dict]) -> list:
        ''' Return the commodities delivered for the builds listed '''
        return self._get_materials(builds, 'Delivered')


    @catch_exceptions
    def find_or_create_progress(self, id:int) -> dict:
        ''' Find or if necessary create progress for a given market '''
        p:dict|None = self.find_progress(id)
        if p != None:
            return p

        prog:dict = {'MarketID': id, 'Required': {}, 'Delivered': {}}
        self.progress.append(prog)

        self.dirty = True
        return prog


    def get_project_id(self, build:dict) -> str|None:
        ''' Get the RC project id for a build '''
        if build.get('ProjectID'): return build.get('ProjectID')
        if build.get('MarketID') == None: return None

        p:dict|None = self.find_progress(build.get('MarketID', ''))
        return p.get('ProjectID') if p != None else None


    @catch_exceptions
    def find_progress(self, id:int|str) -> dict|None:
        ''' Find and return progress for a given market '''
        for p in self.progress:
            if p.get('MarketID', 0) == id or p.get('ProjectID', '') == id:
                return p
        return None


    def is_carrier_linked(self, carrier_id:int) -> bool:
        ''' Whether RC links this carrier to us or to any of our tracked builds '''
        return carrier_id in self.cmdr_fcs or any(carrier_id in p.get('LinkedFC', []) for p in self.progress)

    @catch_exceptions
    def _get_latest_progress(self) -> None:
        '' ' Get progress for tracked RavenColonial builds and update the local state. '''
        # This will get called quite a lot but it only queries tracked builds and uses a lightweight method
        # to only get progress that's changed
        tracked:list[dict] = self.get_tracked_builds()
        for b in tracked:
            if b.get('ProjectID', None) == None:
                continue
            prog:dict|None = self.find_progress(b.get('ProjectID', 0))
            if prog != None: RavenColonial(self).load_project(prog)


    def get_project_ids(self) -> list[str]:
        ''' RavenColonial project IDs of tracked builds '''
        return [pid for b in self.get_tracked_builds() if (pid := self.get_project_id(b))]

    @catch_exceptions
    def update_progress(self, id:int, data:dict, silent:bool = False) -> None:
        ''' Update a progress record '''
        progress:dict|None = self.find_or_create_progress(id)

        # Need to initialize the progress in order to update it properly.
        if progress.get('Required', {}) == {}:
            found:list = self.find_build_any({'MarketID' : id})
            if found[0] == None or found[1] == None:
                Debug.logger.debug(f"Progress can't be initialized, build not found {id}")
                return
            progress['Required'] = self._get_cost(found[1].get('Base Type', ''))
        if progress.get('Delivered', {}) == {}:
            progress['Delivered'] = {c:0 for c in progress['Required'].keys()}

        # Copy over changed/updated data
        for k, v in data.items():
            if k == 'ResourcesRequired': # Handle a ColonisationConstructionDepot event
                req:dict = {re.sub(r"\$(.*)_name;$", r"\1", comm['Name']) : comm['RequiredAmount'] for comm in v}
                deliv:dict = {re.sub(r"\$(.*)_name;$", r"\1", comm['Name']) : comm['ProvidedAmount'] for comm in v}
                if progress.get('Required', None) != req or progress.get('Delivered', None) != deliv:
                    progress['Required'] = req
                    progress['Delivered'] = deliv
                    self.dirty = True
                continue

            if k == 'Remaining': # Handle an RC project event
                deliv:dict = {key : progress['Required'].get(key, 0) - val for key, val in v.items()}
                # Maybe unnecessary but we only take RC delivered numbers if they're ahead
                for comm, amt in deliv.items():
                    if amt > progress['Delivered'].get(comm, 0):
                        self.dirty = True
                        progress['Delivered'][comm] = amt
                continue

            if progress.get(k) != v and k in self.progress_keys:
                progress[k] = v
                self.dirty = True

        if self.dirty == False: return
        self.save('Progress update')
        self.bgstally.ui.window_colonisation.update_display()
        self.bgstally.ui.window_progress.update_display()

        if silent == True: return

        # If it's complete mark it as complete
        if data.get('ConstructionComplete', False) == True:
            self.try_complete_build(progress.get('MarketID', 0))
            return

        # RC Sync if appropriate
        [system, build] = self.find_build_any({'MarketID': progress.get('MarketID', 0)})
        if system != None and build != None and system.get('RCSync', False) == True:
            RavenColonial(self).upsert_project(system, build, progress)


    def _update_cargo(self, state:dict) -> None:
        ''' Update the cargo data. '''
        tmp:dict = {}
        for k, v in state.get('Cargo', {}).items():
            if v > 0: tmp[k.lower()] = v
        self.cargo = tmp

        # Handle notifying RC if appropriate with debouncing.
        if not self.bgstally.state.colonisation_rc_ships or self.cmdr == None: return

        if self._cargo_timer: self.bgstally.ui.frame.after_cancel(self._cargo_timer)
        self._cargo_timer = self.bgstally.ui.frame.after(5000,self._debounce, state)

    def _debounce(self, state:dict) -> None:
        ''' Debounce cargo updates to avoid excessive calls to RC '''
        RavenColonial(self).update_cargo(state)
        RavenColonial(self).get_cargo()

    def _update_market(self, market_id:int|None = None) -> None:
        ''' Update market info from the market object or directly '''
        if market_id == None or self.docked == False:
            self.market = {}
            return

        market:dict = {}
        if self.bgstally.market.available(market_id):
            for name, item in self.bgstally.market.commodities.items():
                if item.get('Stock') > 0:
                    market[item.get('Name')] = item.get('Stock')

        if self.bgstally.market.available(market_id) == False:
            return

        for name, item in self.bgstally.market.commodities.items():
            if 'Stock' in item:
                market[item.get('Name')] = item.get('Stock')
        if market == {}:
            Debug.logger.debug(f"No market update")

        self.market = market


    def _generate_buildid(self, market_id:int|None = None) -> str:
        ''' Generate a unique build id '''
        return f"x{int(time.time())}" if market_id == None else f"&{market_id}"


    @catch_exceptions
    def _load(self) -> None:
        ''' Load state from file '''
        file:str = path.join(self.bgstally.plugin_dir, FOLDER_OTHER_DATA, FILENAME)
        if not path.exists(file):
            return

        with open(file) as json_file:
            try:
                self._from_dict(json.load(json_file))
            except Exception as e:
                Debug.logger.error(f"Failed to load state from file: {e}")
                # backup the corrupted file, make sure it's to a new filename
                backup:str = path.join(self.bgstally.plugin_dir, FOLDER_OTHER_DATA, FILENAME + ".bak")
                i:int = 0
                while path.exists(backup):
                    i += 1
                    backup = path.join(self.bgstally.plugin_dir, FOLDER_OTHER_DATA, FILENAME + f".{i}.bak")
                path.rename(file, backup)

    @catch_exceptions
    def save(self, cause:str = 'Unknown') -> None:
        ''' Save state to file '''

        Debug.logger.debug(f"Saving: {cause}")
        ind:int = 4 if self.bgstally.dev_mode == True else None
        file:str = path.join(self.bgstally.plugin_dir, FOLDER_OTHER_DATA, FILENAME)
        with open(file, 'w') as outfile:
            json.dump(self._as_dict(), outfile, indent=ind)

        self.dirty = False


    def _as_dict(self) -> dict:
        ''' Return a Dictionary representation of our data, suitable for serializing '''

        # System tab order
        def sort_order(item:dict) -> str:
            state:BuildState = BuildState.COMPLETE
            for b in item['Builds']:
                bs:BuildState = self.get_build_state(b)
                if bs == BuildState.PLANNED and state != BuildState.PROGRESS:
                    state = BuildState.PLANNED
                if bs == BuildState.PROGRESS and b.get('Track', False) == True:
                    state = BuildState.PROGRESS
            return state.value

        # We sort the order of systems when saving so that in progress systems are first, then planned, then complete.
        # Fortuitously our desired order matches the reverse alpha of the states
        # We also clean up the system and build entires.
        systems:list = []
        for s in list(sorted(self.get_all_systems(), key=sort_order, reverse=True)):
            system:dict = {k: v for k, v in s.items() if k in self.system_keys}
            builds:list = []
            for i, b in enumerate(system['Builds']):
                if i > 0 and b.get('Base Type', '') == '' and b.get('Name', '') == '': continue
                build:dict = {k: v for k, v in b.items() if k in self.build_keys and v not in ['', "\u0001"]}
                builds.append(build)
            system['Builds'] = builds
            systems.append(system)

        units:list = [v.value for v in self.bgstally.ui.window_progress.units]

        return {
            'Commander': self.cmdr,
            'Docked': self.docked,
            'SystemID': self.system_id,
            'CurrentSystem': self.current_system,
            'Body': self.body,
            'Station': self.station,
            'MarketID': self.market_id,
            'Progress': self.progress,
            'Systems': systems,
            'CargoCapacity': self.cargo_capacity,
            'ProgressView' : self.bgstally.ui.window_progress.view.value,
            'ProgressUnits': units,
            'ProgressColumns': self.bgstally.ui.window_progress.columns,
            'ProgressColumnCarriers': self.bgstally.ui.window_progress.column_carriers,
            'ProgressColumnCarrierMode': self.bgstally.ui.window_progress.column_carrier_mode,
            'BuildIndex'   : self.bgstally.ui.window_progress.build_index,
            'WindowGeometries' : self.window_geometries
            }


    def _from_dict(self, dict:dict) -> None:
        ''' Populate our data from a Dictionary that has been deserialized '''

        self.systems = dict.get('Systems', [])

        # Migration to ubiquitous buildids
        markets:list = [0] # List of marketids for filtering progress
        for system in self.systems:
            for build in system.get('Builds', []):
                if build.get('BuildID', None) == None:
                    self._generate_buildid(build.get('MarketID', None))
                    self.dirty = True
                markets += [v for k, v in build.items() if k == 'MarketID' and v != None and v != '']
                if build.get('Readonly', None) == None:
                    build['Readonly'] = (build.get('State', BuildState.PLANNED) == BuildState.COMPLETE)
                    self.dirty = True
                if build.get('State', None) == BuildState.COMPLETE and build.get('Readonly', None) != True:
                    build['Readonly'] = True
                    self.dirty = True

        for p in dict.get('Progress', []):
            # Clean out old progress entries that are no longer relevant
            if p.get('Updated', None) != None and datetime.now() > datetime.strptime(p.get('Updated', '2025-01-01')[0:10], "%Y-%m-%d") + timedelta(days=90) and \
                (p.get('MarketID', 0) not in markets or p.get('ConstructionComplete', '') == True):
                Debug.logger.debug(f"Info old progress entry {p}")
                continue

            # Migrate to new commodity name format
            if p.get('ResourcesRequired', None) != None:
                p['Required'] = {re.sub(r"\$(.*)_name;$", r"\1", comm['Name']) : comm['RequiredAmount'] for comm in p.get('ResourcesRequired')}
                p['Delivered'] = {re.sub(r"\$(.*)_name;$", r"\1", comm['Name']) : comm['ProvidedAmount'] for comm in p.get('ResourcesRequired')}
                p.pop('ResourcesRequired', None)

            # Migrate to new resource tracking format
            newr = {}
            newd = {}
            for c, v in p.get('Required', {}).items():
                newr[re.sub(r"^\$(.*)_name;$", r"\1", c)] = v
            for c, v in p.get('Delivered', {}).items():
                newd[re.sub(r"^\$(.*)_name;$", r"\1", c)] = v
            p['Required'] = newr
            p['Delivered'] = newd
            self.progress.append(p)

        # This is configuration that can get messed up during an upgrade, no problem, just ignore it and move on.
        try:
            self.cmdr = dict.get('Commander', None)
            self.docked = dict.get('Docked', False)
            self.system_id = dict.get('SystemID', None)
            self.current_system = dict.get('CurrentSystem', None)
            self.body = dict.get('Body', None)
            self.station = dict.get('Station', None)
            self.market_id = dict.get('MarketID', None)
            self.cargo_capacity = dict.get('CargoCapacity', 784)
            self.bgstally.ui.window_progress.view = ProgressView(dict.get('ProgressView', 0))
            if dict.get('ProgressUnits', []) != []:
                self.bgstally.ui.window_progress.units = [ProgressUnits(v) for v in dict.get('ProgressUnits', [])]
            if dict.get('ProgressColumns', None) != None:
                num_headings:int = len(self.bgstally.ui.window_progress.headings)
                self.bgstally.ui.window_progress.columns = [c if c < num_headings else 0 for c in dict.get('ProgressColumns', [])]
            if dict.get('ProgressColumnCarriers', None) != None:
                self.bgstally.ui.window_progress.column_carriers = dict.get('ProgressColumnCarriers', [])
            if dict.get('ProgressColumnCarrierMode', None) != None:
                self.bgstally.ui.window_progress.column_carrier_mode = dict.get('ProgressColumnCarrierMode', [])
            elif dict.get('ProgressColumnCarrierDemand', None) != None: # Migrate from the old boolean demand flag
                self.bgstally.ui.window_progress.column_carrier_mode = ['buy' if v else 'sell' for v in dict.get('ProgressColumnCarrierDemand', [])]
            self.bgstally.ui.window_progress.build_index = dict.get('BuildIndex', 0)
            self.window_geometries = dict.get('WindowGeometries', {})
        except:
            return
