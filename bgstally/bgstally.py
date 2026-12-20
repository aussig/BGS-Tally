import sys
from functools import partial
from os import mkdir, path
from threading import Thread
from time import sleep

import semantic_version
from companion import SERVER_LIVE, CAPIData # type: ignore
from monitor import monitor # type: ignore
from config import appversion, config # type: ignore
import edmc_data # type: ignore

from bgstally.activity import Activity
from bgstally.activitymanager import ActivityManager
from bgstally.apimanager import APIManager
from bgstally.colonisation import Colonisation
from bgstally.config import Config
from bgstally.constants import FOLDER_CARRIERS, FOLDER_OTHER_DATA, UpdateUIPolicy, Vehicle, Location, ShipState, UIState, FleetCarrierType, CheckStates
from bgstally.debug import Debug
from bgstally.discord import Discord
from bgstally.factionmanager import FactionManager
from bgstally.fleetcarrier import FleetCarrier
from bgstally.fleetcarriers import FleetCarriers
from bgstally.formattermanager import ActivityFormatterManager
from bgstally.market import Market
from bgstally.missionlog import MissionLog
from bgstally.objectivesmanager import ObjectivesManager
from bgstally.overlay import Overlay
from bgstally.ravencolonial import RavenColonial
from bgstally.requestmanager import RequestManager
from bgstally.state import State
from bgstally.targetmanager import TargetManager
from bgstally.tick import Tick
from bgstally.ui import UI
from bgstally.prefs import Prefs
from bgstally.updatemanager import UpdateManager
from bgstally.utils import _, get_by_path
from bgstally.webhookmanager import WebhookManager

TIME_TICK_WORKER_PERIOD_S = 60 # 1 minute


class BGSTally:
    """
    Main plugin class
    """
    def __init__(self, plugin_name: str, version: semantic_version.Version):
        self.plugin_name:str = plugin_name
        self.version: semantic_version.Version = version


    def plugin_start(self, plugin_dir: str):
        """
        The plugin is starting up. Initialise all our objects.
        """
        self.plugin_dir = plugin_dir

        # Config Classes
        self.config: Config = Config(self)

        # True only if we are running a dev version
        self.dev_mode: bool = False
        if type(self.version.prerelease) is tuple and len(self.version.prerelease) > 0 and self.version.prerelease[0] == "dev":
            self.dev_mode = True

        # Debug Class
        self.debug: Debug = Debug(self, self.dev_mode)

        # Load sentry to track errors during development - Hard check on "dev" versions ONLY (which never go out to testers)
        # If you are a developer and want to use sentry, download the SDK from  https://github.com/getsentry/sentry-python/releases
        # and copy the `sentry_sdk` folder into the `./thirdparty` folder. And add your full dsn (starting https://) to a 'sentry' entry
        # in config.ini file. Set the plugin version in `load.py` to include a 'dev' prerelease, e.g. "3.3.0-dev"
        #
        # Note that although sentry_sdk is listed in our `requirements-dev.txt`, that's just to keep development tools quiet about the
        # import. It WILL NOT WORK WHEN RUNNING EDMC unless you either install sentry_sdk in EDMC's python environment (and run from source)
        # or copy the sentry_sdk folder into `./thirdparty` as described above.
        if self.dev_mode:
            sys.path.append(path.join(plugin_dir, 'thirdparty'))
            try:
                import sentry_sdk
                sentry_sdk.init(dsn=self.config.apikey_sentry())
                Debug.logger.info("Enabling Sentry Error Logging")
            except:
            #except ImportError:  # This causing harness issues when the sentry sdk exists but no valid key
                pass

        # Debug Class
        self.debug: Debug = Debug(self, self.dev_mode)

        data_filepath = path.join(self.plugin_dir, FOLDER_OTHER_DATA)
        if not path.exists(data_filepath): mkdir(data_filepath)
        carriers_filepath = path.join(data_filepath, FOLDER_CARRIERS)
        if not path.exists(carriers_filepath): mkdir(carriers_filepath)

        # Main Classes
        self.state: State = State(self)
        self.mission_log: MissionLog = MissionLog(self)
        self.target_manager: TargetManager = TargetManager(self)
        self.discord: Discord = Discord(self)
        self.tick: Tick = Tick(self, True)
        self.overlay: Overlay = Overlay(self)
        self.activity_manager: ActivityManager = ActivityManager(self)
        self.fleet_carriers: FleetCarriers = FleetCarriers(self)
        self.market: Market = Market(self)
        self.request_manager: RequestManager = RequestManager(self)
        self.api_manager: APIManager = APIManager(self)
        self.webhook_manager: WebhookManager = WebhookManager(self)
        self.update_manager: UpdateManager = UpdateManager(self)
        self.ui: UI = UI(self)
        self.formatter_manager: ActivityFormatterManager = ActivityFormatterManager(self)
        self.objectives_manager: ObjectivesManager = ObjectivesManager(self)
        self.colonisation: Colonisation = Colonisation(self)
        self.faction_manager: FactionManager = FactionManager(self)
        self.prefs: Prefs = Prefs(self)

        self.tick_thread: Thread = Thread(target=self._tick_worker, name="BGSTally Tick worker")
        self.tick_thread.daemon = True
        self.tick_thread.start()


    @property
    def fleet_carrier(self) -> FleetCarrier:
        """ Our personal carrier. Kept for every caller that only ever cares about their own carrier. """
        return self.fleet_carriers.personal


    def _carrier(self, entry:dict) -> FleetCarrier|None:
        """ The FleetCarrier a journal entry is about, created if CarrierType is given, else None if unknown """
        carrier_id:int = entry.get('CarrierID', entry.get('MarketID', 0))
        if 'CarrierType' in entry:
            return self.fleet_carriers.get(carrier_id, FleetCarrierType(entry['CarrierType']), entry.get('Callsign'))
        return self.fleet_carriers.find(carrier_id)


    def plugin_stop(self):
        """
        The plugin is shutting down.
        """
        self.ui.shut_down()
        self.colonisation.save('Shutdown')
        self.save_data()


    def journal_entry(self, cmdr, is_beta, system, station, entry, state):
        """
        Parse an incoming journal entry and store the data we need
        """
        dirty:bool = False

        # Live galaxy check
        try:
            if not monitor.is_live_galaxy() or is_beta: return
        except Exception as e:
            self.debug.logger.error(f"The EDMC Version is too old, please upgrade to v5.6.0 or later", exc_info=e)
            return

        # Total hack for now. We need cmdr in Activity to allow us to send it to the API when the user changes values in the UI.
        # What **should** happen is each Activity object should be associated with a single CMDR, and then all reporting
        # kept separate per CMDR.
        activity:Activity|None = self.activity_manager.get_current_activity()
        if activity is None:
            Debug.logger.error("No current activity found, cannot process journal entry")
            return
        activity.cmdr = cmdr

        if entry.get('event') in ['StartUp', 'Location', 'FSDJump', 'CarrierJump']:
            activity.system_entered(entry, self.state)
            self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
            self.ui.show_system_info(entry.get('SystemAddress'))
            dirty = True

        if self.state.enable_colonisation: RavenColonial(self.colonisation).get_cargo()

        mission:dict|None = self.mission_log.get_mission(entry.get('MissionID'))

        match entry.get('event'):
            case 'StartUp':
                self.fleet_carriers.refresh_markets(system, station)

            case 'ApproachSettlement' if state['Odyssey']:
                activity.settlement_approached(entry, self.state)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'Bounty':
                activity.bv_received(entry, self.state, cmdr)
                dirty = True

            case 'CapShipBond':
                activity.cap_ship_bond_received(entry, cmdr)
                dirty = True

            case 'Cargo':
                activity.cargo(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

            case 'CargoTransfer':
                # No MarketID in the event, but transfers only happen docked at our own or our squadron's carrier
                docked:FleetCarrier|None = self.fleet_carriers.find(self.colonisation.market_id or 0) if self.colonisation.docked else None
                (docked or self.fleet_carrier).cargo_transfer(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'CarrierDepositFuel':
                if fc := self._carrier(entry): fc.deposit_fuel(entry)

            case 'CarrierJumpCancelled':
                if fc := self._carrier(entry): fc.jump_cancelled(entry)

            case 'CarrierJumpRequest':
                if fc := self._carrier(entry): fc.jump_requested(entry)

            case 'CarrierLocation':
                if fc := self._carrier(entry): fc.carrier_location(entry)

            case 'CarrierStats':
                if fc := self._carrier(entry): fc.stats_received(entry)

            case 'CarrierTradeOrder':
                if fc := self._carrier(entry): fc.trade_order(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

            case 'CollectCargo':
                activity.cargo_collected(entry, self.state)
                dirty = True

            case 'ColonisationSystemClaim':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'ColonisationBeaconDeployed':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'ColonisationConstructionDepot':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'ColonisationContribution':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'CommitCrime':
                activity.crime_committed(entry, self.state)
                dirty = True

            case 'Died':
                self.target_manager.died(entry, system)

            case 'Docked':
                self.state.station_faction = get_by_path(entry, ['StationFaction', 'Name'], self.state.station_faction) # Default to existing value
                self.state.station_type = entry.get('StationType', "")
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                self.ui.show_station_info(station, self.state.station_faction)
                dirty = True

                market_id:int = entry.get('MarketID', 0)
                # Track a third-party carrier. Ours docks as a FleetCarrier too, maybe before its id is known
                if market_id and entry.get('StationType') == 'FleetCarrier' and station != self.fleet_carrier.overview.get('callsign') and \
                    self.state.AutoTrackCarriers.get() == CheckStates.STATE_ON and self.fleet_carriers.find(market_id) is None:
                    self.fleet_carriers.get(market_id, FleetCarrierType.THIRDPARTY, station).overview['currentStarSystem'] = system

                # refresh carrier market data
                self.fleet_carriers.refresh_markets(system, station)

            case 'EjectCargo':
                activity.cargo_ejected(entry)
                dirty = True

            case 'FactionKillBond':
                activity.cb_received(entry, self.state, cmdr)
                dirty = True

            case 'FSSSignalDiscovered':
                self.fleet_carriers.fss_signal(entry)

            case 'Friends' if entry.get('Status') == "Requested":
                self.target_manager.friend_request(entry, system)

            case 'Friends' if entry.get('Status') == "Added":
                self.target_manager.friend_added(entry, system)

            case 'Interdicted':
                self.target_manager.interdicted(entry, system)

            case 'Location' | 'StartUp' if entry.get('Docked') == True:
                self.state.station_faction = get_by_path(entry, ['StationFaction', 'Name'], self.state.station_faction) # Default to existing value
                self.ui.show_station_info(station, self.state.station_faction)
                dirty = True

            case 'Loadout':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

            case 'Market':
                self.market.load()
                if fc := self._carrier(entry): fc.market(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

            case 'MarketBuy':
                activity.trade_purchased(entry, self.state)
                if fc := self._carrier(entry): fc.market_activity(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

                dirty = True

            case 'MarketSell':
                activity.trade_sold(entry, self.state)
                if fc := self._carrier(entry): fc.market_activity(entry)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'MissionAbandoned':
                self.mission_log.delete_mission_by_id(entry.get('MissionID'))
                dirty = True

            case 'MissionAccepted':
                self.mission_log.add_mission(entry.get('Name', ""), entry.get('Faction', ""), entry.get('MissionID', ""), entry.get('Expiry', ""),
                                             entry.get('DestinationSystem', ""), entry.get('DestinationSettlement', ""), system, station,
                                             entry.get('Count', -1), entry.get('PassengerCount', -1), entry.get('KillCount', -1),
                                             entry.get('TargetFaction', ""))
                dirty = True

            case 'MissionCompleted':
                activity.mission_completed(entry, self.mission_log)
                dirty = True

            case 'MissionFailed':
                activity.mission_failed(entry, self.mission_log)
                dirty = True

            case 'Music':
                match entry.get('MusicTrack'):
                    case "MainMenu":
                        self.state.vehicle = Vehicle.UNKNOWN
                        self.state.location = Location.UNKNOWN
                        self.state.ship_state = set()
                    case "FleetCarrier_Managment":
                        self.state.ui_state = UIState.CARRIER_MANAGEMENT

            case 'PowerplayMerits':
                activity.powerplay_merits(entry)
                dirty = True

            case 'ReceiveText':
                self.target_manager.received_text(entry, system)

            case 'RedeemVoucher' if entry.get('Type') == 'bounty':
                activity.bv_redeemed(entry, self.state)
                dirty = True

            case 'RedeemVoucher' if entry.get('Type') == 'CombatBond':
                activity.cb_redeemed(entry, self.state)
                dirty = True

            case 'Resurrect':
                activity.player_resurrected()
                dirty = True

            case 'SearchAndRescue':
                activity.search_and_rescue(entry, self.state)
                dirty = True

            case 'SellExplorationData' | 'MultiSellExplorationData':
                activity.exploration_data_sold(entry, self.state)
                dirty = True

            case 'SellOrganicData':
                activity.organic_data_sold(entry, self.state)
                dirty = True

            case 'ShipTargeted':
                activity.ship_targeted(entry, self.state)
                self.target_manager.ship_targeted(entry, system)
                dirty = True

            case 'Shipyard' | 'StoredShips' | 'ShipyardSwap' | 'ShipyardTransfer':
                self.fleet_carrier.shipyard_event(entry)

            case 'StoredModules':
                self.fleet_carrier.modules_event(entry)

            case 'SupercruiseDestinationDrop':
                activity.destination_dropped(entry, self.state)
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'SupercruiseEntry':
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                activity.supercruise(entry, self.state)

            case 'SupercruiseExit':
                # This doesn't work. There has to be a way to figure out which body we're orbiting/near
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)
                dirty = True

            case 'Undocked' if entry.get('Taxi') == False:
                self.state.station_faction = ""
                self.state.station_type = ""
                self.colonisation.journal_entry(cmdr, is_beta, system, station, entry, state)

            case 'WingInvite':
                self.target_manager.team_invite(entry, system)

        if dirty:
            self.save_data()
            self.api_manager.send_activity(activity, cmdr)

        self.api_manager.send_event(entry, activity, cmdr, mission)

    def dashboard_entry(self, cmdr, is_beta, entry):
        """ Handle dashboard entries to update the state based on the current vehicle, location, ship, and UI states. """

        for item in ["Flags", "Flags2", "GuiFocus"]:
            if item not in entry: entry[item] = 0

        # Determine the current vehicle based on the entry flags
        v_states:dict = {
            Vehicle.SHIP: entry["Flags"] & edmc_data.FlagsInMainShip,
            Vehicle.FIGHTER: entry["Flags"] & edmc_data.FlagsInFighter,
            Vehicle.SRV: entry["Flags"] & edmc_data.FlagsInSRV,
            Vehicle.MULTICREW: entry["Flags2"] & edmc_data.Flags2InMulticrew,
            Vehicle.ON_FOOT: entry["Flags2"] & edmc_data.Flags2OnFoot,
            Vehicle.TAXI: entry["Flags2"] & edmc_data.Flags2InTaxi}
        self.state.vehicle = [v for v, active in v_states.items() if active][0] if any(v_states.values()) else Vehicle.UNKNOWN

        # Location
        l_states:dict = {
            Location.STATION: entry["Flags"] & edmc_data.FlagsDocked,
            Location.PLANET: entry["Flags"] & edmc_data.FlagsLanded,
            Location.STATION: entry["Flags2"] & edmc_data.Flags2OnFootInStation,
            Location.PLANET: entry["Flags2"] & edmc_data.Flags2OnFootOnPlanet,
            Location.HANGAR: entry["Flags2"] & edmc_data.Flags2OnFootInHangar}
        self.state.location = [l for l, active in l_states.items() if active][0] if any(l_states.values()) else Location.SPACE

        # Ship states
        s_states:dict = {
            ShipState.DOCKED: entry["Flags"] & edmc_data.FlagsDocked,
            ShipState.LANDED: entry["Flags"] & edmc_data.FlagsLanded,
            ShipState.GEAR_DOWN: entry["Flags"] & edmc_data.FlagsLandingGearDown,
            ShipState.SHIELDS_UP: entry["Flags"] & edmc_data.FlagsShieldsUp,
            ShipState.SUPERCRUISE: entry["Flags"] & edmc_data.FlagsSupercruise,
            ShipState.FA_OFF: entry["Flags"] & edmc_data.FlagsFlightAssistOff,
            ShipState.HARDPOINTS_DEPLOYED: entry["Flags"] & edmc_data.FlagsHardpointsDeployed,
            ShipState.IN_WING: entry["Flags"] & edmc_data.FlagsInWing,
            ShipState.LIGHTS_ON: entry["Flags"] & edmc_data.FlagsLightsOn,
            ShipState.SCOOP_DEPLOYED: entry["Flags"] & edmc_data.FlagsCargoScoopDeployed,
            ShipState.SILENT_RUNNING: entry["Flags"] & edmc_data.FlagsSilentRunning,
            ShipState.SCOOPING_FUEL: entry["Flags"] & edmc_data.FlagsScoopingFuel,
            ShipState.FSD_MASSLOCKED: entry["Flags"] & edmc_data.FlagsFsdMassLocked,
            ShipState.FSD_CHARGING: entry["Flags"] & edmc_data.FlagsFsdCharging,
            ShipState.FSD_COOLDOWN: entry["Flags"] & edmc_data.FlagsFsdCooldown,
            ShipState.LOW_FUEL: entry["Flags"] & edmc_data.FlagsLowFuel,
            ShipState.OVERHEATING: entry["Flags"] & edmc_data.FlagsOverHeating,
            ShipState.IN_DANGER: entry["Flags"] & edmc_data.FlagsIsInDanger,
            ShipState.BEING_INTERDICTED: entry["Flags"] & edmc_data.FlagsBeingInterdicted,
            ShipState.NIGHTVISION: entry["Flags"] & edmc_data.FlagsNightVision,
            ShipState.FSD_JUMP: entry["Flags"] & edmc_data.FlagsFsdJump
            }

        self.state.ship_state = {s for s, active in s_states.items() if active}

        # UI State
        ui_states:dict = {
            UIState.NO_FOCUS: entry["GuiFocus"] == edmc_data.GuiFocusNoFocus,
            UIState.INTERNAL_PANEL: entry["GuiFocus"] == edmc_data.GuiFocusInternalPanel,
            UIState.EXTERNAL_PANEL: entry["GuiFocus"] == edmc_data.GuiFocusExternalPanel,
            UIState.COMMS_PANEL: entry["GuiFocus"] == edmc_data.GuiFocusCommsPanel,
            UIState.ROLE_PANEL: entry["GuiFocus"] == edmc_data.GuiFocusRolePanel,
            UIState.STATION_SERVICES: entry["GuiFocus"] == edmc_data.GuiFocusStationServices,
            UIState.GALAXY_MAP: entry["GuiFocus"] == edmc_data.GuiFocusGalaxyMap,
            UIState.SYSTEM_MAP: entry["GuiFocus"] == edmc_data.GuiFocusSystemMap,
            UIState.ORRERY: entry["GuiFocus"] == edmc_data.GuiFocusOrrery,
            UIState.FSS: entry["GuiFocus"] == edmc_data.GuiFocusFSS,
            UIState.SAA: entry["GuiFocus"] == edmc_data.GuiFocusSAA,
            UIState.CODEX: entry["GuiFocus"] == edmc_data.GuiFocusCodex
        }
        if self.state.ui_state == UIState.CARRIER_MANAGEMENT and ui_states[UIState.GALAXY_MAP]:
            self.state.ui_state = UIState.CARRIER_GAL_MAP
        else:
            self.state.ui_state = [u for u, active in ui_states.items() if active][0] if any(ui_states.values()) else UIState.NO_FOCUS


    def capi_fleetcarrier(self, data: CAPIData):
        """
        Fleet carrier data received from CAPI
        """
        if data.data == {} or data.get('name') is None or data['name'].get('callsign') is None:
            raise ValueError("Invalid /fleetcarrier CAPI data")

        if data.source_host != SERVER_LIVE:
            return

        self.fleet_carrier.capi_update(data.data)
        self.ui.update_plugin_frame()


    def capi_fleetcarrier_available(self) -> bool:
        """
        Return true if the EDMC version is high enough to provide a callback for /fleetcarrier CAPI
        """
        return callable(appversion) and appversion() >= semantic_version.Version('5.8.0')


    def check_tick(self, uipolicy: UpdateUIPolicy):
        """
        Check for a new tick
        """
        tick_success = self.tick.fetch_tick()

        if tick_success:
            self.new_tick(False, uipolicy)
            return True
        else:
            return tick_success


    def save_data(self):
        """
        Save all data structures
        """
        # TODO: Don't need to save all this all the time, be more selective
        self.mission_log.save()
        self.target_manager.save()
        self.tick.save()
        self.activity_manager.save()
        self.state.save()
        self.fleet_carriers.save_all()
        self.api_manager.save()
        self.webhook_manager.save()
        self.faction_manager.save()


    def new_tick(self, force: bool, uipolicy: UpdateUIPolicy):
        """
        Start a new tick.
        """
        if force: self.tick.force_tick()
        if not self.activity_manager.new_tick(self.tick, force): return

        match uipolicy:
            case UpdateUIPolicy.IMMEDIATE:
                self.ui.update_plugin_frame()
            case UpdateUIPolicy.LATER:
                if self.ui.frame is not None:
                    self.ui.frame.after(1000, partial(self.ui.update_plugin_frame))

        self.overlay.display_message("tickwarn", _("NEW TICK DETECTED!"), True, 180, "green") # LANG: Overlay message


    def _tick_worker(self) -> None:
        """
        Handle tick thread work
        """
        Debug.logger.debug("Starting Tick Worker...")

        while True:
            if config.shutting_down:
                Debug.logger.debug("Shutting down Tick Worker...")
                return

            sleep(TIME_TICK_WORKER_PERIOD_S)

            self.check_tick(UpdateUIPolicy.LATER) # Must not update UI directly from a thread
