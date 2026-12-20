from datetime import datetime, timezone
from urllib.parse import quote
import re
import time
from functools import partial
import requests
from requests import Response
from typing import TYPE_CHECKING, Callable

from bgstally.constants import RequestMethod, BuildState, FleetCarrierType
from bgstally.requestmanager import BGSTallyRequest
from bgstally.debug import Debug
from bgstally.utils import _, get_by_path, catch_exceptions

if TYPE_CHECKING:
    from colonisation import Colonisation
    from bgstally.bgstally import BGSTally
    from bgstally.fleetcarrier import FleetCarrier

RC_API = 'https://ravencolonial.net/api'
RC_COOLDOWN = 30
SHIP_STALE = 900
RC_UNLISTED_COOLDOWN = 1800 # How often to recheck RC for a carrier it doesn't list
TIMEOUT=15

EDSM_BODIES = 'https://www.edsm.net/api-system-v1/bodies?systemName='
EDSM_STATIONS = 'https://www.edsm.net/api-system-v1/stations?systemName='
EDSM_SYSTEM = 'https://www.edsm.net/api-v1/system?showInformation=1&systemName='
EDSM_COOLDOWN = (3600 * 24)

SPANSH_API = 'https://spansh.co.uk/api'
SPANSH_COOLDOWN = (3600 * 24)
SPANSH_MARKET_SIZE = 10 # Stations fetched per commodity, enough to rank every station in the nearest system
SPANSH_MARKET_DAYS = 3 # Ignore markets not updated within this many days
SPANSH_BATCH_SIZE = 20 # Stations fetched by the shared search for several commodities
SPANSH_SETTLED_ROWS = 5 # Rows the shared search needs to find for a commodity before it is trusted

def _parse_time(updated_at:str|None) -> int:
    """ Parse an ISO8601 timestamp or 0 if missing/unparseable """
    if not updated_at: return 0
    try:
        return int(datetime.fromisoformat(updated_at.replace('Z', '+00:00')).timestamp())
    except ValueError:
        return 0


class RavenColonial:
    """
    Class to handle all the data syncing between the colonisation system and RavenColonial.com. It also handles retrieving
    system and body data from Spansh/EDSM as required

    It syncs systems and sites, projects, contributions and fleet carrier cargo.
    Many requests are queued to the request manager to avoid blocking EDMC but some are done synchronously where appropriate.
    """
    _instance = None

    # Singleton pattern
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance


    def __init__(self, colonisation:'Colonisation') -> None:
        # Only initialize if it's the first time
        if hasattr(self, '_initialized'): return

        self.colonisation:Colonisation = colonisation # type: ignore
        if not hasattr(self.colonisation, 'bgstally'):
            return
        self.bgstally:BGSTally = colonisation.bgstally # type: ignore

        # map system parameters between colonisation & raven.
        self.sys_params:dict = {
            'id64': 'SystemAddress',
            'name': 'StarSystem',
            'architect': 'Architect',
            'cmdr': 'RCCommander',
            'open': 'RCOpen',
            'rev': 'Rev',
            'slots': 'BuildSlots',
            'notes': 'Notes',
            'nickname': 'Name'
        }
        # map site/build parameters between colonisation & raven.
        self.site_params:dict = {'id' : 'BuildID',
                                 'name' : 'Name',
                                 'bodyNum' : 'BodyNum',
                                 'buildType' : 'Layout',
                                 'status' : 'State',
                                 'buildId' : 'ProjectID',
                                 'marketId' : 'MarketID'
                                 }
        # Project parameter mapping between colonisation & raven.
        self.project_params:dict = {
            'timestamp': 'Updated',
            'marketId': 'MarketID',
            'systemAddress': 'SystemAddress',
            'buildName': 'Name',
            'buildId': 'ProjectID',
            'systemSiteId': 'BuildID',
            'commodities': 'Remaining',
            'buildType': 'Layout',
            'architectName': 'Architect',
            'timeDue': 'Deadline',
            'bodyName': 'Body',
            'bodyNum': 'BodyNum',
            'bodyType': 'BodyType',
            'complete': 'ConstructionComplete'
            }
        # build state parameters between colonisation & raven.
        self.status_map:dict = {
            'plan': BuildState.PLANNED.value,
            'build': BuildState.PROGRESS.value,
            'complete': BuildState.COMPLETE.value
        }

        self.base_headers:dict = {
            'User-Agent': f"BGSTally/{self.bgstally.version}",
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            "appName": 'BGSally',
            "appVersion": f"{self.bgstally.version}",
            "appDevelopment": 'True'
        }

        self._cache:dict = {} # Cache of responses and response times used to reduce API calls
        self._rc_carriers:set = set() # Carriers RC lists, queried on every refresh
        self._rc_missed:dict = {} # carrier_id -> when RC last said it doesn't list it
        self._initialized = True


    def _headers(self) -> dict:
        """ Return the headers to use for RavenColonial API calls """
        headers:dict = self.base_headers
        if self.colonisation.cmdr != None: headers["rcc-cmdr"] = self.colonisation.cmdr
        if self.bgstally.state.colonisation_rc_api_key != None: headers["rcc-key"] = self.bgstally.state.colonisation_rc_api_key
        return headers


    def is_editable(self, system:dict|None = None) -> bool:
        """ Determine if we can/should edit this system in RavenColonial """

        # General editable system check plus return true if we don't know because it's a new system.
        if system == None or system.get('RCOpen', False) == True:
            return True

        if self.colonisation.cmdr == None or self.bgstally.state.colonisation_rc_api_key == None or self.bgstally.state.colonisation_rc_api_key == '':
            return False

        return self.colonisation.cmdr in [system.get('Architect', None), system.get('RCCommander', None)]


    @catch_exceptions
    def load_system(self, id64:str|None = None, rev:str|None = None, sync:bool = False) -> None:
        """ Retrieve the rcdata data with the latest system data from RC when we start. """

        # Implement cooldown and revision tracking
        if self._cache.get(id64, None) == None: self._cache[id64] = {}

        if self._cache[id64].get('ts', 0) > int(time.time()) - RC_COOLDOWN:
            Debug.logger.info(f"Not refreshing {id64}, too soon {int(time.time()) - self._cache[id64].get('ts', 0)}")
            return

        self._cache[id64]['rev'] = rev
        self._cache[id64]['ts'] = int(time.time())

        # This just returns a commanders list of project (or system?) revisions.
        #url:str = f"{RC_API}/v2/system/revs"
        #response:Response = requests.get(url, headers=self.headers,timeout=TIMEOUT)
        #Debug.logger.info(f"Response for /revs {id64}: {response.status_code} {response}")
        #data:dict = response.json()

        url:str = f"{RC_API}/v2/system/{id64}"
        if sync == True:  # For requested refreshes only
            response:Response = requests.get(url, headers=self._headers(), timeout=TIMEOUT)
            self._load_callback(response.status_code == 200, response)
            return

        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=self._headers(), callback=self._load_callback)


    @catch_exceptions
    def upsert_system(self, system:dict) -> None:
        """ Add a system to RC. """

        if self.is_editable() == False:
            Debug.logger.info("Not updating system in RavenColonial")
            return

        system_name:str = system.get('StarSystem', '')
        # Query the system to see if it exists
        url:str = f"{RC_API}/v2/system/{quote(system_name)}"
        response:Response = requests.get(url, headers=self._headers(), timeout=TIMEOUT)

        # Add a new system to RavenColonial
        if response.status_code == 404:
            url:str = f"{RC_API}/v2/system/{quote(system_name)}/import/"
            response:Response = requests.post(url, headers=self._headers(), timeout=TIMEOUT)

            if response.status_code != 200:
                Debug.logger.error(f"Failed to import system {system_name}: {response.status_code}")
                return

            # Add Builds since (despite the url including /sites) upsert_system only deals with the system not the sites
            for b in system.get('Builds', []):
                self.upsert_site(system, b)


        # Either the data from the original GET or the data from the import.
        data:dict = response.json()

        # RC has updates since our last update so merge RC data (either from the original get or from the import) with system data
        if system.get('Rev', 0) < data.get('rev'):
            Debug.logger.debug(f"Merging updated system data from RC prior to upsert")
            self._merge_system_data(data)

        payload:dict = {}
        for k, v in self.sys_params.items():
            # Only the owner can set the nickname
            if k == 'nickname' and system.get('Architect', None) != self.colonisation.cmdr:
                continue
            if k != 'rev' and system.get(v, None) != None and system.get(v, None) != data.get(k, None):
                payload[k] = system.get(v, '').strip() if isinstance(system.get(v, None), str) else system.get(v, None)

        if payload == {}:
            return

        payload['update'] = []
        payload['delete'] = []
        payload['architect'] = self.colonisation.cmdr if system.get('Architect', None) == None else system.get('Architect', '')

        url:str = f"{RC_API}/v2/system/{quote(system_name)}/sites"
        response:Response = requests.put(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"{url} {response} {response.content}")

        Debug.logger.info(f"RavenColonial system upserted {system_name} {payload}")


    @catch_exceptions
    def complete_project(self, project_id:str) -> None:
        """ Complete a site """

        if self.is_editable() == False:
            Debug.logger.info("Not completing project in RavenColonial")
            return

        url:str = f"{RC_API}/project/{project_id}/complete"

        response:Response = requests.post(url, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code not in [200, 202]:
            Debug.logger.error(f"{url} {response} {response.content}")
            return

        Debug.logger.info(f"RavenColonial project completed {project_id}")


    @catch_exceptions
    def delete_project(self, project_id:str, system:dict) -> None:
        """ Delete a project """

        if self.is_editable(system) == False:
            Debug.logger.info("Not allowed to delete project")
            return

        url:str = f"{RC_API}/project/{project_id}"

        response:Response = requests.delete(url, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code not in [200, 202]:
            Debug.logger.error(f"{url} {response} {response.content}")
            return

        Debug.logger.info(f"RavenColonial project deleted {project_id}")


    @catch_exceptions
    def upsert_site(self, system:dict, data:dict) -> None:
        """ Modify a site (build) in RavenColonial """

        if self.is_editable(system) == False:
            Debug.logger.info(f"Not allowed to upsert site.")
            return

        # Create an ID if necessary
        if data.get('BuildID', None) == None:
            data['BuildID'] = self.colonisation._generate_buildid(data.get('MarketID', None))

        # Add a name since RC requires one at creation but not later
        if data.get('Name', None) == None:
            data['Name'] = ' '

        update:dict = {}
        rev_map:dict = {value: key for key, value in self.status_map.items()}
        for p, m in self.site_params.items():
            if data.get(m, None) == None:
                continue
            rcval = data.get(m, '').strip().lower().replace(' ', '_') if isinstance(data.get(m, None), str) and 'name' not in p.lower() else data.get(m, None)
            if p == 'status' and data.get(m, None) != None: rcval = rev_map[data.get(m, '')]
            update[p] = rcval

        payload:dict = {'update': [update], 'delete':[]}

        url:str = f"{RC_API}/v2/system/{system.get('SystemAddress')}/sites"
        response:Response = requests.put(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"{url} {response} {response.content}")

        Debug.logger.debug(f"RavenColonial site upserted {data.get('Name', '')} {update}")
        # Refresh the system info
        if system.get('SystemAddress', None) != None:
            self.load_system(system.get('SystemAddress', ''), system.get('Rev', 0))


    @catch_exceptions
    def remove_site(self, system:dict, ind:int) -> None:
        """ Remove a site from RavenColonial """

        if self.is_editable(system) == False:
            Debug.logger.info(f"Not allowed to remove site")
            return

        build:dict = system['Builds'][ind]

        if build.get('BuildID', None) == None:
            Debug.logger.warning("RavenColonial modify_site called for non-RC site")
            return

        payload:dict = {'update': [], 'delete':[build.get('BuildID')]}
        url:str = f"{RC_API}/v2/system/{system.get('SystemAddress')}/sites"
        response:Response = requests.put(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"{url} {self._headers()} {response} {response.content}")

        Debug.logger.info(f"RavenColonial site removed {build.get('Name', '')}")

    @catch_exceptions
    def update_build_order(self, system:dict) -> None:
        """ Update the site order in RavenColonial to match our order """

        if self.is_editable(system) == False:
            Debug.logger.info(f"Not allowed to update build order")
            return

        payload:dict = {'update': [], 'delete':[], 'orderIDs': []}
        for b in system.get('Builds', []):
            payload['orderIDs'].append(b.get('BuildID', None))

        url:str = f"{RC_API}/v2/system/{system.get('SystemAddress')}/sites"
        response:Response = requests.put(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"{url} {response} {response.content}")

        Debug.logger.info(f"RavenColonial site order updated for system {system.get('StarSystem', '')}")

    @catch_exceptions
    def _merge_system_data(self, data:dict) -> None:
        """ Merge the data from RavenColonial into the system data """

        system:dict|None = self.colonisation.find_system({'SystemAddress' : data.get('id64', None),
                                                     'StarSystem': data.get('name', None)})
        if system == None:
            Debug.logger.info(f"Can't merge, system {data.get('name', None)} not found")
            return

        mod:dict = {}
        for k, v in self.sys_params.items():
            if data.get(k, None) != None and data.get(k, None) != system.get(v, None):
                mod[v] = data.get(k, '').strip() if isinstance(data.get(k, None), str) else data.get(k, None)

        if get_by_path(data, ['pop', 'pop'], 0) > system.get('Population', 0):
            mod['Population'] = get_by_path(data, ['pop', 'pop'], 0)

        if mod != {}:
            Debug.logger.debug(f"Changes found, modifying system {mod}")
            self.colonisation.modify_system(system, mod)

        tmp:list = system.get('Builds', []).copy()
        for site in data.get('sites', []):
            # A site whose id has become the project id (this is how we find projectids if we're missing them)
            if not re.match(r"^[&x]\d+$", site.get('id', '')) and self.colonisation.find_progress(site.get('id')) != None:
                build:dict|None = self.colonisation.find_build(system, {'Name': site.get('name')})
                if build != None and build.get('MarketID', None) != None:
                    self.colonisation.update_progress(build.get('MarketID', 0), {'ProjectID' : site.get('id')}, True)
            else:
                build = self.colonisation.find_build(system, {'BuildID' : site.get('id', -1), 'Name': site.get('name', -1), 'BodyNum': site.get('bodyNum', -1)})

            # Take this build out of the tmp list because it's still in RC.
            if build != None:
                for i, b in enumerate(tmp):
                    if b.get('BuildID', None) == build.get('BuildID', None):
                        tmp.remove(b)
                        break

            # Avoid creating leftover construction sites
            if build == None and 'Construction Site' in site.get('name', ''):
                if self.colonisation.find_build(system, {'Name': re.sub(r".* Construction Site: ", "", site.get('name'))}) != None:
                    continue

            self._sync_build(system, build if build != None else {}, site)

        # Remove any planned builds that are no longer in RC, leave in progress or completed alone
        for b in tmp:
            if b.get('State', '') != BuildState.PLANNED: continue
            self.colonisation.remove_build(system, b.get('BuildID', ''), True)

        self._reorder_builds(system, data.get('sites', []))


    def _sync_build(self, system:dict, build:dict, site:dict) -> None:
        """ Update our records with the latest RavenColonial build (site) details """

        deets:dict = {}
        for p, m in self.site_params.items():
            # Skip placeholder responses
            if p == 'bodyNum' and site.get(p, -1) == -1: continue

            # strip, initcap and replace spaces in strings except for id and buildid, name, architectName and cmdr
            rcval = site.get(p, '').strip().title().replace('_', ' ') if isinstance(site.get(p, None), str) and p not in ['id', 'buildId', 'name', 'architectName', 'cmdr'] else site.get(p, None)
            if p == 'status' and site[p] in self.status_map.keys(): rcval = self.status_map[site[p]]
            if rcval != None and rcval != build.get(m, None):
                deets[m] = rcval

        if deets == {}:
            return

        if build == {}:
            self.colonisation.add_build(system, deets, True)
        else:
            self.colonisation.modify_build(system, build.get('BuildID', ''), deets, True)

        # An in progress build (project). Need to update it.
        if deets.get('State', '') == BuildState.PROGRESS and deets.get('ProjectID', '') != '':
            self.load_project({'ProjectID': deets.get('ProjectID', '')})


    def _reorder_builds(self, system:dict, sites:list) -> None:
        """ Reorder the builds in the system to match the order from RavenColonial """

        new_order:list = []
        for s in sites:
            build:dict|None = self.colonisation.find_build(system, {'BuildID' : s.get('id', -1), 'Name': s.get('name', -1), 'BodyNum': s.get('bodyNum', -1)})
            if build != None:
                new_order.append(build)

        if new_order == [] or new_order == system.get('Builds', []):
            return

        for build in system.get('Builds', []):
            if build not in new_order:
                new_order.append(build)

        #Debug.logger.debug(f"New build order: {[k.get('Name', '') for k in new_order]} old: {[k.get('Name', '') for k in system.get('Builds', [])]}")
        self.colonisation.modify_system(system, {'Builds': new_order})


    @catch_exceptions
    def _load_callback(self, success:bool, response:Response, request:BGSTallyRequest|None = None) -> None:
        """ Process the results of querying RavenColonial for the system details """

        if success == False:
            Debug.logger.error(f"System load failed {response.content if response != None else 'No response'}")
            return

        data:dict = response.json()
        system:dict|None = self.colonisation.find_system({'SystemAddress': data.get('id64', None),
                                                        'StarSystem': data.get('name', None)})
        if system == None:
            Debug.logger.info(f"System {data.get('id64', None)} not found")
            return

        if self._cache[data['id64']].get('rev', -1) == data['rev']:
            Debug.logger.debug(f"System hasn't changed no update required")
            return

        self._cache[data['id64']]['rev'] = data['rev']
        self._merge_system_data(data)


    @catch_exceptions
    def create_project(self, system:dict, build:dict, progress:dict) -> str|None:
        """ Create a new project in RavenColonial """

        if self.is_editable() == False:
            Debug.logger.info("Not creating project in RavenColonial")
            return

        # Use /api/System/{systemAddress}/{marketid} to query for an existing project
        # and return it if one exists already
        Debug.logger.debug(f"{system.get('SystemAddress', '')}")
        url:str = f"{RC_API}/system/{system.get('SystemAddress', '')}/{build.get('MarketID', '')}"
        response:Response = requests.get(url, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code == 200:
            data:dict = response.json()
            projectid:str|None = data.get('buildId', None)
            if projectid != None:
                Debug.logger.info(f"Project already exists in RavenColonial {projectid}")
                return projectid

        payload:dict = {}
        for k, v in self.project_params.items():
            rcval:dict|None = None

            if k == 'bodyName': # Reconstruction the bodyname if we're able
                if system.get('Name', None) != None and build.get('Body', None) != None:
                    rcval = system.get('Name', '') + ' ' + build.get('Body', '')
            if progress.get(v, None) != None:
                rcval = progress.get(v, '').strip().lower().replace(' ', '_') if isinstance(progress.get(v, None), str) and 'name' not in k.lower() else progress.get(v, None)
            elif build.get(v, None) != None:
                rcval = build.get(v, '').strip().lower().replace(' ', '_') if isinstance(build.get(v, None), str) and 'name' not in k.lower() else build.get(v, None)
            elif system.get(v, None) != None:
                rcval = system.get(v, '').strip().lower().replace(' ', '_') if isinstance(system.get(v, None), str) and 'name' not in k.lower() else system.get(v, None)
            elif k == 'commodities' and  progress != {}:
                rcval = {re.sub(r"\$(.*)_name;", r"\1", k).lower() : v for k,v in progress.get('Required', {}).items()}

            if rcval != None and v not in ['ProjectID', 'Updated']:
                payload[k] = rcval

        url:str = f"{RC_API}/project/"
        response:Response = requests.put(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        projectid:str|None = None

        if response.status_code in [200, 202]:
            data:dict = response.json()
            projectid = data.get('buildId', None)

        if response.status_code == 409:
            # This probably only happens if someone's done something weird like deleting & recreating a build.
            projectid = build.get('ProjectID', None)

        if projectid == None:
            Debug.logger.error(f"Project not found {response}")
            return

        self.colonisation.update_progress(progress.get('MarketID', 0), {'ProjectID': projectid}, True)

        # Link the project to us.
        url:str = f"{RC_API}/project/{projectid}/link/{self.colonisation.cmdr}"
        response:Response = requests.put(url, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code not in [200, 202]:
            Debug.logger.error(f"{url} {response} {response.content}")
            return

        Debug.logger.info(f"RavenColonial project created {projectid}")
        return projectid


    @catch_exceptions
    def upsert_project(self, system:dict, build:dict, progress:dict) -> None:
        """ Update build progress """

        if self.is_editable() == False:
            Debug.logger.info("Not updating project in RavenColonial")
            return

        # Create project if we don't have an id.
        if progress.get('ProjectID', None) == None:
            projectid:str|None = self.create_project(system, build, progress)
            if projectid == None:
                Debug.logger.error("Failed to create project in RavenColonial")
                return
            progress['ProjectID'] = projectid

        # Update project
        payload:dict = {}
        for k, v in self.project_params.items():
            rcval = None
            if progress.get(v, None) != None:
                rcval = progress.get(v, '').strip().lower().replace(' ', '_') if isinstance(progress.get(v, None), str) and 'name' not in k.lower() else progress.get(v, None)
            elif build.get(v, None) != None:
                rcval = build.get(v, '').strip().lower().replace(' ', '_') if isinstance(build.get(v, None), str) and 'name' not in k.lower() else build.get(v, None)
            elif system.get(v, None) != None:
                rcval = system.get(v, '').strip().lower().replace(' ', '_') if isinstance(system.get(v, None), str) and 'name' not in k.lower() else system.get(v, None)
            elif k == 'commodities' and progress != {}:
                rcval = {re.sub(r"\$(.*)_name;", r"\1", k).lower() : v - progress['Delivered'].get(k) for k,v in progress.get('Required', {}).items()}

            if rcval != None and v != 'Updated':
                payload[k] = rcval

        if payload == self._cache.get(f"upsert_{progress.get('ProjectID', '')}", {}): return
        self._cache[f"upsert_{progress.get('ProjectID', '')}"] = payload

        url:str = f"{RC_API}/project/{progress.get('ProjectID')}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.PATCH, payload=payload, headers=self._headers(), callback=self._project_callback)


    @catch_exceptions
    def _project_callback(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        """ Process the results of querying RavenColonial """
        if not response:
            Debug.logger.warning(f"Project submission failed {success} {response.status_code if response != None else 'No response'} response.content [{response.content if response != None else 'No response'}] request [{request}]")
            return
        if response.status_code == 404:
            Debug.logger.info(f"Project not found, cannot update {response} Response.content [{response.content}] Request [{request}]")
            # Get projectid from request endpoint
            m:re.Match|None = re.search(r"/project/([^/]+)", request.endpoint)
            pid:str|None = m.group(1) if m != None else None
            # Remove this project ID from progress
            if pid != None:
                self.colonisation.update_progress(int(pid), {'ProjectID': None}, True)
            return

        if success == False:
            Debug.logger.warning(f"Project submission failed {success} {response.status_code} response.content [{response.content}] request [{request}]")
            return

        data:dict = response.json()
        self.colonisation.update_progress(data.get('buildId', 0), {'Updated': re.sub(r"\.\d+\+00:00$", "Z", str(data.get('timestamp')))}, True)


    @catch_exceptions
    def load_cmdr_fcs(self) -> None:
        """ Load the carriers RC links to this commander """
        if not self.colonisation.cmdr: return

        url:str = f"{RC_API}/cmdr/{quote(self.colonisation.cmdr)}/fc/all"
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=self._headers(),
                                                    callback=partial(self._cmdr_fcs_callback, self.colonisation.cmdr))


    @catch_exceptions
    def _cmdr_fcs_callback(self, cmdr:str, success:bool, response:Response, request:BGSTallyRequest|None = None) -> None:
        """ Store the commander's linked carriers """
        if not success or response.status_code != 200:
            Debug.logger.warning(f"Commander carrier load failed {response}")
            return
        if cmdr != self.colonisation.cmdr: return

        self.colonisation.cmdr_fcs = {int(fc['marketId']) for fc in response.json() or [] if fc.get('marketId') is not None}
        Debug.logger.debug(f"RC carriers linked to {cmdr}: {self.colonisation.cmdr_fcs}")


    @catch_exceptions
    def load_project(self, progress:dict) -> None:
        """ Load the latest project data from RavenColonial """

        projectid:str|None = progress.get('ProjectID', None)
        if projectid == None: return

        url:str = f"{RC_API}/project/poll"
        payload:list = [projectid]
        response:Response = requests.post(url, headers=self._headers(), json=payload, timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"Error for {url} {response} {response.content}")
            return

        if response.content == '0001-01-01T00:00:00+00:00':
            Debug.logger.error(f"Error with load project, doesn't exist")
            return

        data:dict = response.json()
        if re.sub(r"\.\d+\+00:00$", "Z", data[projectid]) == progress.get('Updated', ''):
            return

        url = f"{RC_API}/project/{projectid}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=self._headers(), callback=self._load_project_callback)


    @catch_exceptions
    def _load_project_callback(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        """ Process the results of querying RavenColonial for the project details """
        if response != None and response.status_code == 404:
            Debug.logger.info(f"Project not found, {response} Response.content [{response.content}] Request [{request}]")
            # Remove this project ID from progress
            m:re.Match|None = re.search(r"/project/([^/]+)", request.endpoint)
            pid:str|None = m.group(1) if m != None else None
            if pid != None:
                self.colonisation.update_progress(int(pid), {'ProjectID': None}, True)
            return
        if success == False:
            Debug.logger.error(f"Project load failed {response}")
            return

        data:dict = response.json()
        self._cache[f"project_{data.get('buildId')}"] = data.get('timestamp')
        update:dict = {}
        for k, v in self.project_params.items():
            if data.get(k, None) == None:
                continue
            if k == 'timestamp':
                update[v] = re.sub(r"\.\d+\+00:00$", "Z", str(data.get(k, None)))
                continue
            update[v] = data.get(k, '') if isinstance(data.get(k, None), str) and 'name' not in k.lower() else data.get(k, None)

        if data.get('linkedFC') is not None:
            # Carriers RC considers linked to this build -- used to gate which third-party carriers we push to RC
            update['LinkedFC'] = [int(fc['marketId']) for fc in data['linkedFC'] if fc.get('marketId') is not None]
            update['LinkedFCSystems'] = [int(fc['id64']) for fc in data['linkedFC'] if fc.get('id64')]

        if update != {}:
            self.colonisation.update_progress(data.get('marketId', 0), update, True)


    @catch_exceptions
    def update_cargo(self, state:dict) -> None:
        """ Publish our ship's cargo to RavenColonial """
        if not self.bgstally.state.colonisation_rc_ships or self.colonisation.cmdr == None: return

        # Filter cargo list to just colonisation commodities
        cargo:dict = {k: v for k, v in state.get('Cargo', {}).items()
                      if k.lower() in self.colonisation.colonisation_commodities}
        if cargo == self._cache.get('ship_cargo'): return

        Debug.logger.info(f"Updating ship cargo to {self.colonisation.cargo} from {self._cache.get('ship_cargo')}")

        self._cache['ship_cargo'] = dict(cargo)
        payload:dict = {'cmdr': self.colonisation.cmdr, 'name': state.get('ShipName') or state.get('ShipIdent') or '',
                        'type': state.get('ShipType') or '', 'maxCargo': self.colonisation.cargo_capacity, 'cargo': cargo}
        self.bgstally.request_manager.queue_request(f"{RC_API}/cmdr/currentShip", RequestMethod.POST, payload=payload,
                                                    headers=self._headers(), callback=self._update_cargo_callback)


    def _update_cargo_callback(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        """ Log a failed cargo update """
        Debug.logger.debug(f"Cargo update callback success: {success} {response}")
        if success: return
        self._cache.pop('ship_cargo', None)
        Debug.logger.warning(f"Ship cargo publish failed {response} {getattr(response, 'content', '')}")


    @catch_exceptions
    def get_cargo(self) -> None:
        """ Load cargo on other commanders' ships for our tracked projects """
        now:int = int(time.time())
        if not self.bgstally.state.colonisation_rc_ships or self._cache.get('ships_ts', 0) > now - 15: return

        col:'Colonisation' = self.colonisation
        pids:list = col.get_project_ids()
        if not pids: return

        systems:set = {b.get('SystemAddress') for b in col.get_tracked_builds()}
        systems |= {s for p in col.progress for s in p.get('LinkedFCSystems', [])}
        if col.system_id in systems: self._cache['ships_near'] = now
        if self._cache.get('ships_near', 0) < now - 300: return # Like SrvSurvey, keep watching 5 min after leaving

        self._cache['ships_ts'] = now
        self.bgstally.request_manager.queue_request(f"{RC_API}/project/ships", RequestMethod.POST, payload=pids,
                                                    headers=self._headers(), callback=self._load_cargo_callback)


    @catch_exceptions
    def _load_cargo_callback(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        """ Store other commanders' ships, ignoring ours and stale ones """
        if not success:
            Debug.logger.warning(f"Ship cargo load failed {response}")
            return

        me:str = (self.colonisation.cmdr or '').lower()
        cutoff:int = int(time.time()) - SHIP_STALE
        self.colonisation.ships = [s for s in response.json() or []
                                   if str(s.get('cmdr', '')).lower() != me and _parse_time(s.get('time')) > cutoff]
        if self.bgstally.ui.frame: self.bgstally.ui.frame.after(0, self.bgstally.ui.window_progress.update_display)


    @catch_exceptions
    def record_contribution(self, project_id:int, contributions:list[dict]) -> None:
        """ Record colonisation contributions made """

        payload:dict = {re.sub(r"\$(.*)_name;$", r"\1", c.get('Name', '').lower()): c.get('Amount', 0) for c in contributions}

        # Which of the following to use?
        url:str = f"{RC_API}/project/{project_id}/contribute/{self.colonisation.cmdr}"
        response:Response = requests.post(url, json=payload, headers=self._headers(), timeout=TIMEOUT)
        if response.status_code not in [200, 202]:
            Debug.logger.error(f"{url} {response} {response.content}")
            return

        Debug.logger.debug(f"RavenColonial project contribution accepted {project_id}")


    @catch_exceptions
    def update_carrier(self, fc:'FleetCarrier', changed:bool = True) -> None:
        """ Push this carrier's cargo/buy/sell orders to RavenColonial, merged onto its current record, if warranted """
        # RC doesn't support squadron carriers for updates.
        if not changed or fc.carrier_type == FleetCarrierType.SQUADRON: return
        if self.colonisation.cmdr == None or not self.colonisation.is_carrier_linked(fc.carrier_id): return
        if self.bgstally.state.colonisation_rc_api_key == None or self.bgstally.state.colonisation_rc_api_key == '':
            Debug.logger.info("Not updating carrier in RavenColonial")
            return

        # Only the GET for RC's other fields (name, system, etc.) is cached and reused, since those
        # rarely change and don't need re-fetching before every single push.
        cache_key:str = f'push_{fc.carrier_id}'
        cached:dict|None = self._cache.get(cache_key)
        if cached and cached['ts'] > int(time.time()) - RC_COOLDOWN:
            Debug.logger.debug(f"Reusing cached RC record for carrier {fc.carrier_id}, skipping GET")
            self._push_carrier(fc, dict(cached['doc']))
            return

        url:str = f"{RC_API}/fc/{fc.carrier_id}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=self._headers(), callback=partial(self._carrier_fetched_callback, fc))


    @catch_exceptions
    def _carrier_fetched_callback(self, fc:'FleetCarrier', success:bool, response:Response, request:BGSTallyRequest) -> None:
        """ Continue the async cargo push once we have the carrier's current RavenColonial record """
        if success == False or response.status_code != 200: return

        view:dict = response.json()
        self._cache[f'push_{fc.carrier_id}'] = {'ts': int(time.time()), 'doc': view}
        self._push_carrier(fc, view)


    def _push_carrier(self, fc:'FleetCarrier', view:dict) -> None:
        """ Merge our current cargo/buy/sell onto an RC carrier record and push it """
        inventory:dict = fc.get_cargo_data()
        cargo:dict = {comm: int(item['cargo']) for comm, item in inventory.items() if item.get('cargo') is not None}
        # RC only leaves its own stored cargo untouched when this is null
        view['cargo'] = cargo if cargo else None
        view['sales'] = [{'name': comm, 'price': item.get('price', 0), 'total': item.get('sell', 0)}
                          for comm, item in inventory.items() if item.get('sell', 0) > 0]
        view['purchases'] = [{'name': comm, 'price': item.get('price', 0), 'outstanding': item.get('buy', 0)}
                             for comm, item in inventory.items() if item.get('buy', 0) > 0]

        url:str = f"{RC_API}/fc/{fc.carrier_id}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.PUT, payload=view, headers=self._headers(),
                                                    callback=partial(self._carrier_callback, fc, cargo))


    @catch_exceptions
    def _carrier_callback(self, fc:'FleetCarrier', cargo:dict, success:bool, response:Response,
                          request:BGSTallyRequest|None = None) -> None:
        """ Process the results of updating a carrier's cargo in RavenColonial """
        if success == False or response.status_code != 200:
            Debug.logger.warning(f"Error updating carrier {response} {response.content if response else ''}")
            return

        if cargo: fc._rc_last_cargo = cargo # So RC handing our own push back isn't mistaken for a fresh reading

        Debug.logger.debug(f"RavenColonial carrier update submitted: {response}")


    def get_carrier(self, marketid:int, result_fnc:Callable[[dict|None], None]) -> None:
        """ Queue a fetch of RC's view of a carrier, calling back with it normalized for merge(), or None """
        # Most carriers aren't on RC, so only recheck those occasionally
        if marketid not in self._rc_carriers and self._rc_missed.get(marketid, 0) > int(time.time()) - RC_UNLISTED_COOLDOWN:
            result_fnc(None)
            return

        url:str = f"{RC_API}/fc/{marketid}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=self._headers(),
                                                    callback=partial(self._carrier_get_callback, marketid, result_fnc))


    @catch_exceptions
    def _carrier_get_callback(self, marketid:int, result_fnc:Callable[[dict|None], None], success:bool, response:Response|None,
                              request:BGSTallyRequest) -> None:
        """ Note whether RC lists this carrier, then pass on its normalized record """
        found:bool = success and response is not None and response.status_code == 200
        if found: self._rc_carriers.add(marketid)
        if response is not None and response.status_code == 404:
            self._rc_carriers.discard(marketid)
            self._rc_missed[marketid] = int(time.time())

        result_fnc(self._normalize_carrier(response.json()) if found and response is not None else None)


    @catch_exceptions
    def _normalize_carrier(self, data:dict) -> dict|None:
        """ Convert an RC carrier record into FleetCarrier.merge()'s normalized envelope """
        which:str = str(data.get('name', data.get('marketId')))
        cargo:dict = {comm: {'cargo': qty} for comm, qty in data.get('cargo', {}).items()}

        # 'sales'/'purchases' may be entirely absent if whoever last pushed this carrier never populated them
        if data.get('sales', []) or data.get('purchases', []):
            for entry in cargo.values(): entry['sell'] = 0; entry['buy'] = 0
            for sale in data.get('sales') or []:
                comm:str = sale.get('name', '')
                if comm == '': continue
                cargo.setdefault(comm, {})['sell'] = int(sale.get('total', 0))
                cargo[comm]['price'] = int(sale.get('price', 0))
            for purchase in data.get('purchases') or []:
                comm = purchase.get('name', '')
                if comm == '': continue
                cargo.setdefault(comm, {})['buy'] = int(purchase.get('outstanding', 0))
                cargo[comm]['price'] = int(purchase.get('price', 0))
            Debug.logger.debug(f"RC carrier {which} ({data.get('lastRefresh')}) has order data: {cargo}")
        else:
            Debug.logger.debug(f"RC carrier {which} ({data.get('lastRefresh')}) only has cargo data: {cargo}")

        return {
            'timestamp': _parse_time(data.get('lastRefresh')),
            'overview': {
                'callsign': data.get('name'),
                'name': data.get('displayName'),
                'currentStarSystem': data.get('systemName'),
            },
            'cargo': cargo,
        }




class EDSM:
    """
    Class to retrieve system, body and station data from EDSM.
    """
    _instance = None

    # Singleton pattern
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        # Only initialize if it's the first time
        if hasattr(self, '_initialized'): return
        self._initialized = True
        # Details to retrieve for bodies from EDSM
        #self.body_details:list = ['name', 'bodyId', 'type', 'subType', 'terraformingState', 'isLandable', 'rotationalPeriodTidallyLocked', 'atmosphereType', 'volcanismType', 'rings', 'reserveLevel', 'distanceToArrival']
        self.body_details:list = ['name', 'bodyId', 'type', 'subType', 'isLandable', 'atmosphereType', 'volcanismType', 'rings', 'reserveLevel', 'distanceToArrival', 'solarMasses', 'solarRadius', 'earthMasses', 'radius', 'surfaceTemperature', 'surfacePressure', 'isScoopable', 'gravity']

    @catch_exceptions
    def import_stations(self, system_name:str) -> None:
        """ Retrieve the stations in a system """
        if system_name == None or system_name == '':
            Debug.logger.info("No system name")
            return

        # Check when we last updated this system
        if not hasattr(RavenColonial(self), '_initialized'): return
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem': system_name})
        if system == None:
            Debug.logger.info(f"Unknown system {system_name}")
            return

        if system.get('Updated', 0) > int(time.time()) - EDSM_COOLDOWN:
            Debug.logger.info(f"Not refreshing stations for {system_name}, too soon {int(time.time()) - system.get('Updated', 0)}")
            return

        url:str = f"{EDSM_STATIONS}{quote(system_name)}"
        RavenColonial(self).bgstally.request_manager.queue_request(url, RequestMethod.GET, callback=self._stations)


    @catch_exceptions
    def _stations(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        ''' Process the results of querying ESDM for the stations in a system '''

        data:dict = response.json()
        if data.get('name', None) == None:
            Debug.logger.warning(f"Stations response did not contain a name, ignoring")
            return
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem': data.get('name')})
        if system == None:
            Debug.logger.warning(f"Stations didn't find system {data.get('name')}")
            return

        stations:list = list(k for k in sorted(data.get('stations', []), key=lambda item: item['marketId']))
        for base in stations:
            # Ignore these
            if base.get('type', '') in ['Fleet Carrier'] or 'ColonisationShip' in base.get('name', ''):
                continue

            name:str = base.get('name', '')
            type:str = base.get('type', 'Unknown')
            state:BuildState = BuildState.COMPLETE
            if name == '$EXT_PANEL_ColonisationShip:#index=1;':
                if len(stations) > 1: # This hangs around but only matters if it's the only station in the system.
                    continue
                type = 'Orbital'
                name = ''
                state = BuildState.PROGRESS

            if RavenColonial(self).colonisation.find_build(system, {'MarketID': base.get('marketId'), 'Name': name}) != None:
                Debug.logger.debug(f"Build {name} already exists in system {data.get('name')}, skipping")
                continue

                            # Avoid creating leftover construction sites
            if 'Construction Site' in name:
                if RavenColonial(self).colonisation.find_build(system, {'Name': re.sub(r".* Construction Site: ", "", name)}) != None:
                    Debug.logger.debug(f"Skipping build {name}")
                    continue

            if 'Construction Site' in name:
                build = RavenColonial(self).colonisation.find_build(system, {'MarketID': base.get('marketId', 0), 'Name': name})
                state = BuildState.PROGRESS

            body:str = get_by_path(base, ['body', 'name'], '')
            body = body.replace(system.get('StarSystem', '') + ' ', '')

            build:dict|None = {
                'Base Type': base.get('type'),
                'StationEconomy': base.get('economy'),
                'State': state,
                'Name': name,
                'MarketID': base.get('marketId'),
                'Location': type,
                'Body': body,
                }
            RavenColonial(self).colonisation.add_build(system, build)
            Debug.logger.debug(f"Added station {build} to system {data.get('name')}")

        RavenColonial(self).bgstally.ui.window_colonisation.update_display()


    @catch_exceptions
    def import_system(self, system_name:str) -> None:
        """ Retrieve the details of a system """
        if system_name == None or system_name == '':
            Debug.logger.info("No system name")
            return

        if not hasattr(RavenColonial(self), '_initialized'): return

        # Check when we last updated this system
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem': system_name})
        if system == None:
            Debug.logger.info(f"Unknown system {system_name}")
            return

        if system.get('EDSMUpdated', 0) > int(time.time()) - EDSM_COOLDOWN:
            Debug.logger.info(f"Not refreshing {system_name}, too soon")
            return

        url:str = f"{EDSM_SYSTEM}{quote(system_name)}"
        RavenColonial(self).bgstally.request_manager.queue_request(url, RequestMethod.GET, callback=self._system_callback)
        return


    @catch_exceptions
    def _system_callback(self, success:bool, response:Response, request:BGSTallyRequest) -> None:
        ''' Process the results of querying ESDM for the system details '''
        data:dict = response.json()
        if data.get('name', None) == None:
            Debug.logger.warning(f"system didn't contain a name, ignoring")
            return
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem' : data.get('name')})
        if system == None:
            Debug.logger.warning(f"system didn't find system {data.get('name')}")
            return

        changes:dict = {'Population' : get_by_path(data, ['information', 'population'], None),
                        'Economy' : get_by_path(data, ['information', 'economy'], None),
                        'Security' : get_by_path(data, ['information', 'security'], None),
                        'EDSMUpdated' : int(time.time())
                        }
        if get_by_path(data, ['information', 'secondEconomy'], 'None') != 'None':
            changes['Economy'] += "/" + get_by_path(data, ['information', 'secondEconomy'])

        RavenColonial(self).colonisation.modify_system(system, changes)


    @catch_exceptions
    def import_bodies(self, system_name:str) -> None:
        """ Retrieve the bodies in a system """
        if system_name == None or system_name == '':
            Debug.logger.info("No system name")
            return

        if not hasattr(RavenColonial(self), '_initialized'): return

        # Check when we last updated this system
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem': system_name})
        if system == None:
            Debug.logger.info(f"Unknown system {system_name}")
            return

        if system.get('Bodies', None) != None and system.get('Bodies', [{}])[0].get('parentId', None) != None:
            Debug.logger.info(f"Already have body info for {system_name}")
            return

        url:str = f"{EDSM_BODIES}{quote(system_name)}"
        # We're going to do this synchronously since we need the data before we can proceed and it's a one-time call.
        response:Response = requests.get(url, headers=RavenColonial(self).base_headers, timeout=TIMEOUT)
        if response.status_code == 200:
            self._bodies(True, response)
        return


    def _bodies(self, success:bool, response:Response, request:BGSTallyRequest|None = None) -> None:
        ''' Process the results of querying ESDM for the bodies in a system '''

        data:dict = response.json()
        if data.get('name', None) == None:
            Debug.logger.info(f"Bodies didn't contain a name, ignoring")
            return
        system:dict|None = RavenColonial(self).colonisation.find_system({'StarSystem' : data.get('name')})
        if system == None:
            Debug.logger.info(f"Bodies didn't find system {data.get('name')}")
            return

        # Only record the body details that we need since returns an enormous amount of data.
        bodies:list = []

        all_body_ids:list = [b.get('bodyId', -1) for b in data.get('bodies', [])]
        for b in data.get('bodies', []):
            v:dict = {'parentId': 0, 'features': []}
            for k in self.body_details:
                if b.get(k, None): v[k] = b.get(k)
            if b.get('parents', None) != None:
                # Find the first parent that we have a body record for
                for p in b.get('parents', []):
                    if p.values() != [] and list(p.values())[0] in all_body_ids:
                        v['parentId'] = list(p.values())[0]
                        break

            if b.get('belts', None) != None:
                for belt in b.get('belts', []):
                    if belt.get('type', '') == 'Ring':
                        v['rings'] = v.get('rings', 0) + 1

                v['belts'] = len(b.get('belts', []))


            # Terraformable
            if b.get('terraformingState', '') == 'Terraformable': v['features'].append(_('Terraformable')) # LANG: Terraformable body feature label
            # Tidally locked
            if b.get('rotationalPeriodTidallyLocked') == True: v['features'].append(_('Tidally Locked')) # LANG: Tidally locked body
            # Atmosphere
            if b.get('atmosphereType', 'No atmosphere') != 'No atmosphere': v['features'].append(_('Atmosphere')) # LANG: Atmosphere body feature label
            # Landable
            if b.get('isLandable') == True: v['features'].append(_('Landable')) # LANG: Landable body feature label
            # Volcanism
            if b.get('type') == 'Planet' and b.get('volcanismType', 'No volcanism') != 'No volcanism': v['features'].append(_('Geological')) # LANG: Volcanism  (Geo) body feature label
            # Rings
            if b.get('rings', []) != []: v['features'].append(_('Rings')) # LANG: Rings body feature label

            bodies.append(v)

        bodies[0]['parentId'] = 0 # The first star has no parent, set to 0 for ease of use later.
        RavenColonial(self).colonisation.modify_system(system, {'Bodies' : bodies})


class Spansh:
    """
    Class to retrieve system, body and station data from Spansh.
    """
    _instance = None

    # Singleton pattern
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, bgstally:'BGSTally'):
        # Only initialize if it's the first time
        if not hasattr(self, '_initialized'):
            self.system_cache:dict = {} # Spansh has a single endpoint for all system data so cache it here rather than requerying.
            self.market_cache:dict = {} # (system, commodity, minimum) -> best markets, dropped when the commander leaves the system
            self.market_here:str|None = None # The commander's system when market_cache was filled
            self._initialized = True
        self.bgstally:BGSTally = bgstally
        self.body_details = ['name', 'bodyId', 'type', 'subType', 'terraformingState', 'isLandable', 'rotationalPeriodTidallyLocked', \
                             'atmosphereType', 'volcanismType', 'rings', 'reserveLevel', 'distanceToArrival']

    def import_stations(self, system_name:str) -> None:
        return self._get_details(system_name, 'stations')

    def import_system(self, system_name:str) -> None:
        return self._get_details(system_name, 'system')

    def import_bodies(self, system_name:str) -> None:
        return self._get_details(system_name, 'bodies')

    @catch_exceptions
    def find_markets(self, wanted:dict, system:str, result_fnc:Callable[[str, list], object]) -> None:
        """ Find the best nearby markets for each commodity in wanted (symbol -> amount needed), calling back once per commodity """
        if self.bgstally.colonisation.current_system != self.market_here:
            self.market_cache.clear()
            self.market_here = self.bgstally.colonisation.current_system

        pending:dict = {} # symbol -> (English name, amount needed)
        for symbol, minimum in wanted.items():
            english:str|None = self.bgstally.ui.commodities.get(symbol, {}).get('EnglishName')
            if english is None:
                result_fnc(symbol, [])
                continue

            if (system, symbol, minimum) in self.market_cache:
                result_fnc(symbol, self.market_cache[(system, symbol, minimum)])
                continue

            pending[symbol] = (english, minimum)

        if not pending: return

        if len(pending) == 1:
            symbol, (name, minimum) = next(iter(pending.items()))
            self._search(system, name, minimum, SPANSH_MARKET_SIZE, partial(self._markets_callback, (system, symbol, minimum), name,
                                                                            result_fnc))
            return

        # One search for the nearest stations selling any of them, then only chase the commodities that search didn't settle
        floor:int = min(minimum for _name, minimum in pending.values())
        self._search(system, [name for name, _minimum in pending.values()], floor, SPANSH_BATCH_SIZE,
                     partial(self._batch_callback, system, pending, result_fnc))

    def _search(self, system:str, names:str|list, minimum:int, size:int, callback:Callable) -> None:
        """ Queue a Spansh station search for recently updated markets with a commodity, or any of several, in stock """
        filters:dict = {'market': [{'name': names, 'supply': {'comparison': '<=>', 'value': [max(1, minimum), 1_000_000_000]}}],
                        'market_updated_at': {'comparison': '<=>', 'value': [f"now-{SPANSH_MARKET_DAYS}d", 'now']}}
        payload:dict = {'filters': filters, 'reference_system': system, 'size': size, 'page': 0,
                        'sort': [{'distance': {'direction': 'asc'}}]}
        self.bgstally.request_manager.queue_request(f"{SPANSH_API}/stations/search", RequestMethod.POST, payload=payload, attempts=3,
                                                    callback=callback)

    def _market_row(self, s:dict, name:str) -> dict:
        """ Format one market row """
        entry:dict = next((m for m in s.get('market', []) if m.get('commodity') == name), {})
        return {'system': s.get('system_name', ""),
                'station': s.get('name', ""),
                'distance': s.get('distance') or 0,
                'arrival': s.get('distance_to_arrival'),
                'large': bool(s.get('has_large_pad')),
                'type': 'S' if s.get('is_planetary') else 'C' if 'carrier' in s.get('type', "").lower() else 'O',
                'supply': entry.get('supply', 0),
                'updated': s.get('market_updated_at', "")
                }

    def _best(self, rows:list, minimum:int) -> list:
        """ The nearest market, orbital before surface before carrier, plus a second only if it improves on the first """
        rows.sort(key=lambda r: (r['distance'], 'OSC'.index(r['type']), r['arrival'] if r['arrival'] is not None else float('inf')))
        best:list = rows[:1]
        for r in rows[1:]:
            first:dict = best[0]
            if r['distance'] < first['distance'] or ('OSC'.index(r['type']) < 'OSC'.index(first['type'])) \
                or (r['supply'] > 2 * minimum >= first['supply']) or (r['large'] and not first['large']):
                best.append(r)
                break

        return best

    @catch_exceptions
    def _markets_callback(self, key:tuple, name:str, result_fnc:Callable[[str, list], object], success:bool,
                          response:Response, request:BGSTallyRequest) -> None:
        """ Reduce a single commodity's station search to its best rows """
        _system, symbol, minimum = key
        stations:list = response.json().get('results', []) if success and response is not None else []
        best:list = self._best([self._market_row(s, name) for s in stations], minimum)
        if success: self.market_cache[key] = best # Failures aren't cached so they can be retried
        result_fnc(symbol, best)

    @catch_exceptions
    def _batch_callback(self, system:str, pending:dict, result_fnc:Callable[[str, list], object], success:bool,
                        response:Response, request:BGSTallyRequest) -> None:
        """ Settle each commodity from the shared station search if it has enough rows, or search for it on its own """
        if not success or response is None:
            for symbol in pending: result_fnc(symbol, [])
            return

        stations:list = response.json().get('results', [])
        for symbol, (name, minimum) in pending.items():
            rows:list = [r for r in (self._market_row(s, name) for s in stations) if r['supply'] >= max(1, minimum)]
            best:list = self._best(rows, minimum)
            ideal:bool = bool(best) and best[0]['type'] == 'O' and best[0]['large'] and best[0]['supply'] > 2 * minimum
            if len(stations) < SPANSH_BATCH_SIZE or len(rows) >= SPANSH_SETTLED_ROWS or ideal:
                self.market_cache[(system, symbol, minimum)] = best
                result_fnc(symbol, best)
                continue

            self._search(system, name, minimum, SPANSH_MARKET_SIZE, partial(self._markets_callback, (system, symbol, minimum),
                                                                            name, result_fnc))

    def get_market(self, fc:'FleetCarrier', result_fnc:Callable[[dict|None], None]) -> None:
        """ Queue a fetch of a carrier's Spansh market, calling back with it normalized for merge(), or None """
        if fc.carrier_id == 0:
            result_fnc(None)
            return

        url:str = f"{SPANSH_API}/station/{fc.carrier_id}"
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, headers=RavenColonial(self.bgstally.colonisation).base_headers,
                                                    callback=partial(self._market_get_callback, result_fnc))


    @catch_exceptions
    def _market_get_callback(self, result_fnc:Callable[[dict|None], None], success:bool, response:Response|None,
                             request:BGSTallyRequest) -> None:
        """ Pass on the normalized Spansh market, or None if the fetch failed """
        result_fnc(self._normalize_market(response.json().get('record', {})) if success and response is not None else None)


    def _normalize_market(self, record:dict) -> dict:
        """ Convert a Spansh station record into FleetCarrier.merge()'s normalized envelope """
        cargo:dict = {}
        for m in record.get('market', []):
            comm:str = self._resolve_commodity(m.get('commodity', ''))
            if comm == '': continue

            # The game only ever has one active price per commodity, so buy_price/sell_price collapse to one
            cargo[comm] = {
                'locName': m.get('commodity', comm),
                'category': m.get('category', 'Unknown'),
                'sell': m.get('supply', 0),
                'buy': m.get('demand', 0),
                'price': m.get('buy_price', 0) or m.get('sell_price', 0),
            }

        return {
            'timestamp': _parse_time(record.get('market_updated_at')),
            'overview': {
                'callsign': record.get('name'),
                'name': record.get('carrier_name'),
                'currentStarSystem': record.get('system_name'),
            },
            'cargo': cargo,
        }

    def _resolve_commodity(self, name:str) -> str:
        """ Resolve a Spansh commodity display name (e.g. "Agri-Medicines") to our internal symbol """
        commodities:dict = self.bgstally.ui.commodities
        symbol:str|None = next((s for s, c in commodities.items() if c.get('Name', '').lower() == name.lower()), None)
        return symbol or re.sub(r'[^a-z0-9]', '', name.lower())

    @catch_exceptions
    def find_carrier(self, callsign:str) -> int|None:
        """ Resolve a carrier's callsign to its market id """
        url:str = f"{SPANSH_API}/search?q={quote(callsign)}"
        response:Response = requests.get(url, headers=RavenColonial(self.bgstally.colonisation).base_headers, timeout=TIMEOUT)
        if response.status_code != 200:
            return None

        for result in response.json().get('results', []):
            record:dict = result.get('record', {})
            if record.get('name', '').lower() == callsign.lower():
                return record.get('market_id')
        return None

    @catch_exceptions
    def _get_by_name(self, system_name:str) -> dict|None: # UNUSED
        """ Retrieve the system address from Spansh """
        system:dict|None = self.bgstally.colonisation.find_system({'StarSystem': system_name})
        if system == None:
            Debug.logger.info(f"Unknown system {system_name}")
            return

        if system.get('SystemAddress', None) != None:
            return system.get('SystemAddress', None)

        url:str = f"{SPANSH_API}/search?q={quote(system_name)}"
        response:Response = requests.get(url, headers=RavenColonial(self.bgstally.colonisation).base_headers, timeout=TIMEOUT)
        if response.status_code != 200:
            Debug.logger.error(f"Query system response for {system_name}: {response.status_code}")
            return None
        data:dict = response.json()

        return get_by_path(data.get('results',[])[0], ['record'], None)


    @catch_exceptions
    def _get_details(self, system_name:str, which:str) -> None:
        """ Retrieve a system's details """
        if system_name == None or system_name == '':
            Debug.logger.info("No system name given")
            return

        # Check when we last updated this system
        if not hasattr(RavenColonial._instance, '_initialized'): return

        system:dict|None = self.bgstally.colonisation.find_system({'StarSystem': system_name})
        if system == None:
            Debug.logger.info(f"Unknown system {system_name}")
            return

        # In cache? Then use it.
        if self.system_cache.get(system_name, None) != None and system.get('SpanshUpdated', 0) < int(time.time()) - SPANSH_COOLDOWN:
            match which:
                case 'bodies': return self._update_bodies(system, self.system_cache[system_name])
                case 'stations': return self._update_stations(system, self.system_cache[system_name])
                case 'system': return self._update_system(system, self.system_cache[system_name])

        # Too soon? Don't re-query
        if system.get('SpanshUpdated', 0) > int(time.time()) - SPANSH_COOLDOWN:
            return

        # Do it the efficient way since we have the address
        if system.get('SystemAddress', None) != None:
            url:str = f"{SPANSH_API}/system/{system.get('SystemAddress', None)}"
            self.bgstally.request_manager.queue_request(url, RequestMethod.GET, callback=partial(self._callback, system, which))
            return

        url:str = f"{SPANSH_API}/search?q={quote(system_name)}"
        #response:Response = requests.get(url, headers=RavenColonial(self.bgstally.colonisation).base_headers, timeout=TIMEOUT)
        self.bgstally.request_manager.queue_request(url, RequestMethod.GET, callback=partial(self._callback, system, which))


    @catch_exceptions
    def _callback(self, system:dict, which: str, success:bool, response:Response, request:BGSTallyRequest) -> None:
        ''' Process the results of querying Spansh for the system details '''
        if success == False:
            Debug.logger.error(f"System query failed {response.content}")
            return

        data:dict = response.json()
        if isinstance(data.get('results', None), list):
            for d in data.get('results', []):
                if d.get('type', None) == 'system':
                    data = d
                    break

        if data.get('record', None) == None:
            Debug.logger.error("failed to get system record")
            return

        data = data.get('record', {})

        if data.get('name', None) == None:
            Debug.logger.warning(f"System didn't contain a name, ignoring {data}")
            return

        self.system_cache[data.get('id64', None)] = data
        match which:
            case 'bodies': return self._update_bodies(system, data)
            case 'stations': return self._update_stations(system, data)
            case 'system': return self._update_system(system, data)


    @catch_exceptions
    def _update_system(self, system:dict, data:dict) -> None:
        """ Update the system details"""
        update:dict = {}
        update['Population'] = data.get('population', None)
        update['Economy'] = data.get('primary_economy', None)
        if data.get('primary_economy', None) != None and data.get('secondary_economy', 'None') != None:
            update['Economy'] += "/" + data.get('secondary_economy', '')
        update['Security'] = data.get('security', None)
        update['SystemAddress'] = data.get('id64', None)
        update['SpanshUpdated'] = int(time.time())

        self.bgstally.colonisation.modify_system(system, update)


    @catch_exceptions
    def _update_stations(self, system:dict, data:dict) -> None:
        ''' Process the results of querying for the stations in a system '''
        if data.get('stations', 'None') == 'None':
            Debug.logger.debug(f"No stations")
            return

        Debug.logger.debug(f"Updating stations in {system.get('StarSystem')}")
        stations:list = list(k for k in sorted(data.get('stations', []), key=lambda item: item['market_id']))
        for base in stations:
            # Ignore these
            if base.get('type', '') in ['Drake-Class Carrier'] or \
                '$EXT_PANEL_ColonisationShip;' in base.get('name', '') or \
                    ('ColonisationShip' in base.get('name', '') and len(stations) > 1):
                continue

            name:str = base.get('name', '')
            market_id:int = base.get('market_id', 0)
            state:BuildState = BuildState.PROGRESS if 'Construction Site' in name else BuildState.COMPLETE

            if self.bgstally.colonisation.find_build(system, {'MarketID': market_id, 'Name': name}) != None:
                Debug.logger.debug(f"Build {name} already exists in system {data.get('name')}, skipping")
                continue

            # Look for a completed base with the same name since depots sometimes hang around.
            if 'Construction Site' in base.get('name', '') and \
                self.bgstally.colonisation.find_build(system, {'Name': re.sub(r".* Construction Site: ", "", base.get('name'))}) != None:
                    Debug.logger.debug(f"Skipping construction site {base.get('name')}")
                    continue

            build:dict = {
                'Base Type': base.get('type'),
                'StationEconomy': base.get('economy'),
                'State': state,
                'Name': name,
                'MarketID': market_id
                }
            Debug.logger.debug(f"Adding station {base.get('name', '')} to system {data.get('name')} {build}")
            self.bgstally.colonisation.add_build(system, build)


    @catch_exceptions
    def _update_bodies(self, system:dict, data:dict) -> None:
        ''' Process the results of querying Spansh for the bodies in a system '''
        if data.get('name', None) == None:
            Debug.logger.warning(f"bodies didn't contain a name, ignoring")
            return

        # Only record the body details that we need since returns an enormous amount of data.
        bodies:list = []
        for b in data.get('bodies', []):
            v:dict = {}
            for k in self.body_details:
                if b.get(k, None): v[k] = b.get(k)
            if b.get('parents', None) != None:
                v['parents'] = len(b.get('parents', []))
            bodies.append(v)

        if bodies != []:
            self.bgstally.colonisation.modify_system(system, {'Bodies': bodies})
