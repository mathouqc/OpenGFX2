class SlopTown extends GSInfo {
	function GetAuthor()      { return "SLOPenGFX"; }
	function GetName()        { return "SlopTown"; }
	function GetDescription() { return "Founds a city in the middle of the map and lets it grow at once, or builds one industry of every kind, for sprite screenshots"; }
	function GetVersion()     { return 1; }
	function GetDate()        { return "2026-12-25"; }
	function CreateInstance() { return "SlopTown"; }
	function GetShortName()   { return "SLTN"; }
	function GetAPIVersion()  { return "15"; }
	function GetSettings() {
		AddSetting({name = "houses", description = "How often the city grows, 0 for no city", default_value = 0, min_value = 0, max_value = 1000, flags = GSInfo.CONFIG_NONE});
		AddSetting({name = "industries", description = "First type of industry to build, 0 for none", default_value = 0, min_value = 0, max_value = 100, flags = GSInfo.CONFIG_NONE});
		AddSetting({name = "only", description = "1 to build that type only", default_value = 0, min_value = 0, max_value = 1, flags = GSInfo.CONFIG_NONE});
	}
}
RegisterGS(SlopTown());
