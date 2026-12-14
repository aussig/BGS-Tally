import tkinter as tk
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bgstally.bgstally import BGSTally

from bgstally.debug import Debug
from config import config #type: ignore

from bgstally.constants import CheckStates, DiscordActivity, FavouriteActivity, Vehicle, Location, ShipState, UIState

class State:
    """
    Manage plugin user state and preferences
    """

    def __init__(self, bgstally: 'BGSTally'):
        self.bgstally: BGSTally = bgstally
        self.load()


    def load(self):
        """
        Load our state
        """
        # UI preference fields
        self.Status:tk.StringVar = tk.StringVar(value=config.get_str('BGST_Status', default=CheckStates.STATE_ON))
        self.ColonisationStatus:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationStatus', default=CheckStates.STATE_ON))
        self.AutoUpdateStatus:tk.StringVar = tk.StringVar(value=config.get_str('BGST_AutoUpdateStatus', default=CheckStates.STATE_ON))
        self.EnableOverlayCurrentTick:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayCurrentTick', default=CheckStates.STATE_ON))
        self.EnableOverlayActivity:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayActivity', default=CheckStates.STATE_ON))
        self.EnableOverlayTWProgress:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayTWProgress', default=CheckStates.STATE_ON))
        self.EnableOverlaySystem:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlaySystem', default=CheckStates.STATE_ON))
        self.EnableOverlayWarning:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayWarning', default=CheckStates.STATE_ON))
        self.EnableOverlayCarrier:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayCarrier', default=CheckStates.STATE_ON))
        self.AutoTrackCarriers:tk.StringVar = tk.StringVar(value=config.get_str('BGST_AutoTrackCarriers', default=CheckStates.STATE_OFF))
        self.EnableOverlayCMDR:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayCMDR', default=CheckStates.STATE_ON))
        self.EnableOverlayObjectives:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayObjectives', default=CheckStates.STATE_ON))
        self.OverlayObjectivesMode:tk.StringVar = tk.StringVar(value=config.get_str('BGST_OverlayObjectivesMode', default="2"))
        self.EnableOverlayColonisation:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlayColonisation', default=CheckStates.STATE_ON))
        self.EnableSystemActivityByDefault:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableSystemActivityByDefault', default=CheckStates.STATE_ON))
        self.EnableShowMerits:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableShowMerits', default=CheckStates.STATE_ON))
        self.DetailedInf:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DetailedInf', default=CheckStates.STATE_OFF))
        self.DetailedTrade:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DetailedTrade', default=CheckStates.STATE_ON))
        self.DiscordActivity:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DiscordActivity', default=DiscordActivity.BOTH))
        self.DiscordAvatarURL:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DiscordAvatarURL', default=""))
        self.DiscordBGSTWAutomatic:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DiscordBGSTWAutomatic', default=CheckStates.STATE_OFF))
        self.FavouriteActivityMode:tk.StringVar = tk.StringVar(value=config.get_str('BGST_FavouriteActivityMode', default=FavouriteActivity.IGNORE))
        self.UseColonisationName:tk.StringVar = tk.StringVar(value=config.get_str('BGST_UseColonisationName', default=CheckStates.STATE_OFF))

        self.ColonisationMaxCommodities:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationMaxCommodities', default="20"))
        self.ColonisationRCAPIKey:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationRCAPIKey', default=""))
        self.ColonisationRCAutoSync:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationRCAutoSync', default=CheckStates.STATE_ON))
        self.ColonisationRCShipCargo:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationRCShipCargo', default=CheckStates.STATE_OFF))
        self.ColonisationBuildMode:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ColonisationBuildMode', default="auto"))

        self.plugin_hidden:bool = (config.get_str('BGST_PluginHidden', default=CheckStates.STATE_OFF) == CheckStates.STATE_ON)

        self.FcCargo:tk.StringVar = tk.StringVar(value=config.get_str('BGST_FcCargo', default="Both"))
        self.FcLocker:tk.StringVar = tk.StringVar(value=config.get_str('BGST_FcLocker', default="Both"))
        self.FcCooldown:tk.StringVar = tk.StringVar(value=config.get_str('BGST_FcCooldown', default="both"))

        # Legacy values migrating to new names
        # TODO: Remove migration in future version
        self.ShowZeroActivitySystems:tk.StringVar = tk.StringVar(value=config.get_str('BGST_ShowZeroActivity', default=config.get_str('XShowZeroActivity', default=CheckStates.STATE_ON)))
        self.AbbreviateFactionNames:tk.StringVar = tk.StringVar(value=config.get_str('BGST_AbbreviateFactions', default=config.get_str('XAbbreviate', default=CheckStates.STATE_OFF)))
        self.IncludeSecondaryInf:tk.StringVar = tk.StringVar(value=config.get_str('BGST_SecondaryInf', default=config.get_str('XSecondaryInf', default=CheckStates.STATE_ON)))
        self.DiscordUsername:tk.StringVar = tk.StringVar(value=config.get_str('BGST_DiscordUsername', default=config.get_str('XDiscordUsername', default="Set Discord Name Here")))
        self.EnableOverlay:tk.StringVar = tk.StringVar(value=config.get_str('BGST_EnableOverlay', default=config.get_str('XEnableOverlay', default=CheckStates.STATE_ON)))
        self.current_system_id:str = config.get_str('BGST_CurrentSystemID', default=config.get_str('XCurrentSystemID', default=""))
        self.station_faction:str = config.get_str('BGST_StationFaction', default=config.get_str('XStationFaction', default = ""))
        self.station_type:str = config.get_str('BGST_StationType', default=config.get_str('XStationType', default =""))

        # TODO: Remove deletion in future version
        config.delete('XShowZeroActivity', suppress=True)  # Remove legacy config keys
        config.delete('XAbbreviate', suppress=True) # Remove legacy config keys
        config.delete('XSecondaryInf', suppress=True)  # Remove legacy config keys
        config.delete('XDiscordUsername', suppress=True)  # Remove legacy config keys
        config.delete('XEnableOverlay', suppress=True)  # Remove legacy config keys
        config.delete('XCurrentSystemID', suppress=True)  # Remove legacy config keys
        config.delete('XStationFaction', suppress=True)  # Remove legacy config keys
        config.delete('XStationType', suppress=True)  # Remove legacy config keys
        config.delete('XStatus', suppress=True)  # Remove legacy config keys
        config.delete('XDiscordPostStyle', suppress=True)  # Remove legacy config keys
        config.delete('BGST_FavouriteActivity', suppress=True)  # Remove renamed key

        # Persistent values
        self.discord_lang:str|None = config.get_str('BGST_DiscordLang', default="")
        self.discord_formatter:str|None = config.get_str('BGST_DiscordFormatter', default="")

        # Non-persistent values
        self.last_settlement_approached:dict = {}
        self.last_spacecz_approached:dict = {}
        self.last_megaship_approached:dict = {}
        self.last_ships_targeted:dict = {}
        self.last_ship_targeted:dict = {}

        self.vehicle:Vehicle = Vehicle.UNKNOWN
        self.location:Location = Location.UNKNOWN
        self.ship_state:set[ShipState] = set()  # Set of current ship states
        self.ui_state:UIState = UIState.NO_FOCUS

        self.refresh()

    def set_plugin_hidden(self, hidden:bool) -> None:
        ''' Persist whether the whole plugin is hidden or shown '''
        self.plugin_hidden = hidden
        config.set('BGST_PluginHidden', CheckStates.STATE_ON if hidden else CheckStates.STATE_OFF)

    def refresh(self):
        """
        Update all our mirror thread-safe values from their tk equivalents
        """
        # Overlay booleans
        self.enable_overlay:bool = (self.EnableOverlay.get() == CheckStates.STATE_ON)
        self.enable_overlay_current_tick:bool = (self.EnableOverlayCurrentTick.get() == CheckStates.STATE_ON)
        self.enable_overlay_activity:bool = (self.EnableOverlayActivity.get() == CheckStates.STATE_ON)
        self.enable_overlay_tw_progress:bool = (self.EnableOverlayTWProgress.get() == CheckStates.STATE_ON)
        self.enable_overlay_system:bool = (self.EnableOverlaySystem.get() == CheckStates.STATE_ON)
        self.enable_overlay_warning:bool = (self.EnableOverlayWarning.get() == CheckStates.STATE_ON)
        self.enable_overlay_cmdr:bool = (self.EnableOverlayCMDR.get() == CheckStates.STATE_ON)
        self.enable_overlay_objectives:bool = (self.EnableOverlayObjectives.get() == CheckStates.STATE_ON)
        self.enable_overlay_colonisation:bool = (self.EnableOverlayColonisation.get() == CheckStates.STATE_ON) and (self.ColonisationStatus.get() == CheckStates.STATE_ON)
        self.enable_overlay_carrier:bool = (self.EnableOverlayCarrier.get() == CheckStates.STATE_ON)
        # Other booleans
        self.abbreviate_faction_names:bool = (self.AbbreviateFactionNames.get() == CheckStates.STATE_ON)
        self.secondary_inf:bool = (self.IncludeSecondaryInf.get() == CheckStates.STATE_ON)
        self.detailed_inf:bool = (self.DetailedInf.get() == CheckStates.STATE_ON)
        self.detailed_trade:bool = (self.DetailedTrade.get() == CheckStates.STATE_ON)
        self.discord_bgstw_automatic:bool = (self.DiscordBGSTWAutomatic.get() == CheckStates.STATE_ON)
        self.showmerits:bool = (self.EnableShowMerits.get() == CheckStates.STATE_ON)
        self.use_colonisation_name:bool = (self.UseColonisationName.get() == CheckStates.STATE_ON)
        self.enable_colonisation:bool = (self.ColonisationStatus.get() == CheckStates.STATE_ON)

        # Non booleans
        self.overlay_objectives_mode:int = int(self.OverlayObjectivesMode.get())
        self.favourite_activity_mode:str = str(self.FavouriteActivityMode.get())
        self.fc_cooldown:str = str(self.FcCooldown.get())
        self.colonisation_rc_api_key:str = str(self.ColonisationRCAPIKey.get())
        self.colonisation_rc_sync:bool = (self.ColonisationRCAutoSync.get() == CheckStates.STATE_ON) and self.colonisation_rc_api_key != ""
        self.colonisation_rc_ships:bool = (self.ColonisationRCShipCargo.get() == CheckStates.STATE_ON) and self.colonisation_rc_api_key != ""


    def save(self):
        """
        Save our state
        """

        # UI preference fields
        config.set('BGST_Status', self.Status.get())
        config.set('BGST_ColonisationStatus', self.ColonisationStatus.get())
        config.set('BGST_AutoUpdateStatus', self.AutoUpdateStatus.get())
        config.set('BGST_ShowZeroActivity', self.ShowZeroActivitySystems.get())
        config.set('BGST_AbbreviateFactions', self.AbbreviateFactionNames.get())
        config.set('BGST_SecondaryInf', self.IncludeSecondaryInf.get())
        config.set('BGST_DiscordUsername', self.DiscordUsername.get())
        config.set('BGST_EnableOverlay', self.EnableOverlay.get())
        config.set('BGST_EnableOverlayCurrentTick', self.EnableOverlayCurrentTick.get())
        config.set('BGST_EnableOverlayActivity', self.EnableOverlayActivity.get())
        config.set('BGST_EnableOverlayTWProgress', self.EnableOverlayTWProgress.get())
        config.set('BGST_EnableOverlaySystem', self.EnableOverlaySystem.get())
        config.set('BGST_EnableOverlayWarning', self.EnableOverlayWarning.get())
        config.set('BGST_EnableOverlayCMDR', self.EnableOverlayCMDR.get())
        config.set('BGST_EnableOverlayObjectives', self.EnableOverlayObjectives.get())
        config.set('BGST_OverlayObjectivesMode', self.OverlayObjectivesMode.get())
        config.set('BGST_EnableOverlayColonisation', self.EnableOverlayColonisation.get())
        config.set('BGST_EnableOverlayCarrier', self.EnableOverlayCarrier.get())
        config.set('BGST_AutoTrackCarriers', self.AutoTrackCarriers.get())
        config.set('BGST_EnableSystemActivityByDefault', self.EnableSystemActivityByDefault.get())
        config.set('BGST_EnableShowMerits', self.EnableShowMerits.get())
        config.set('BGST_DetailedInf', self.DetailedInf.get())
        config.set('BGST_DetailedTrade', self.DetailedTrade.get())
        config.set('BGST_DiscordActivity', self.DiscordActivity.get())
        config.set('BGST_DiscordAvatarURL', self.DiscordAvatarURL.get())
        config.set('BGST_DiscordBGSTWAutomatic', self.DiscordBGSTWAutomatic.get())
        config.set('BGST_FcCargo', self.FcCargo.get())
        config.set('BGST_FcLocker', self.FcLocker.get())
        config.set('BGST_FcCooldown', self.FcCooldown.get())
        config.set('BGST_ColonisationMaxCommodities', self.ColonisationMaxCommodities.get())
        config.set('BGST_ColonisationRCAPIKey', self.ColonisationRCAPIKey.get())
        config.set('BGST_ColonisationRCAutoSync', self.ColonisationRCAutoSync.get())
        config.set('BGST_ColonisationRCShipCargo', self.ColonisationRCShipCargo.get())
        config.set('BGST_ColonisationBuildMode', self.ColonisationBuildMode.get())
        config.set('BGST_FavouriteActivityMode', self.FavouriteActivityMode.get())
        config.set('BGST_UseColonisationName', self.UseColonisationName.get())

        # Persistent values
        config.set('BGST_CurrentSystemID', self.current_system_id if self.current_system_id != None else "")
        config.set('BGST_StationFaction', self.station_faction if self.station_faction != None else "")
        config.set('BGST_StationType', self.station_type if self.station_type != None else "")
        config.set('BGST_DiscordLang', self.discord_lang if self.discord_lang != None else "")
        config.set('BGST_DiscordFormatter', self.discord_formatter if self.discord_formatter != None else "")
