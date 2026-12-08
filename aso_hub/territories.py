"""Country names for the codes the stores use: three letters in App Store Connect's
reviews (ISO 3166-1 alpha-3), two letters in the download reports and Google Play's
files (alpha-2). Also the language codes Google Play gives reviews instead of a country."""

NAMES = {
    "AFG": "Afghanistan", "AGO": "Angola", "AIA": "Anguilla", "ALB": "Albania", "ARE": "United Arab Emirates",
    "ARG": "Argentina", "ARM": "Armenia", "ATG": "Antigua and Barbuda", "AUS": "Australia", "AUT": "Austria",
    "AZE": "Azerbaijan", "BEL": "Belgium", "BEN": "Benin", "BFA": "Burkina Faso", "BGR": "Bulgaria",
    "BHR": "Bahrain", "BHS": "Bahamas", "BIH": "Bosnia and Herzegovina", "BLR": "Belarus", "BLZ": "Belize",
    "BMU": "Bermuda", "BOL": "Bolivia", "BRA": "Brazil", "BRB": "Barbados", "BRN": "Brunei", "BTN": "Bhutan",
    "BWA": "Botswana", "CAN": "Canada", "CHE": "Switzerland", "CHL": "Chile", "CHN": "China", "CIV": "Côte d'Ivoire",
    "CMR": "Cameroon", "COD": "Congo (DRC)", "COG": "Congo", "COL": "Colombia", "CPV": "Cape Verde",
    "CRI": "Costa Rica", "CYM": "Cayman Islands", "CYP": "Cyprus", "CZE": "Czechia", "DEU": "Germany",
    "DMA": "Dominica", "DNK": "Denmark", "DOM": "Dominican Republic", "DZA": "Algeria", "ECU": "Ecuador",
    "EGY": "Egypt", "ESP": "Spain", "EST": "Estonia", "FIN": "Finland", "FJI": "Fiji", "FRA": "France",
    "FSM": "Micronesia", "GAB": "Gabon", "GBR": "United Kingdom", "GEO": "Georgia", "GHA": "Ghana",
    "GMB": "Gambia", "GNB": "Guinea-Bissau", "GRC": "Greece", "GRD": "Grenada", "GTM": "Guatemala",
    "GUY": "Guyana", "HKG": "Hong Kong", "HND": "Honduras", "HRV": "Croatia", "HUN": "Hungary",
    "IDN": "Indonesia", "IND": "India", "IRL": "Ireland", "IRQ": "Iraq", "ISL": "Iceland", "ISR": "Israel",
    "ITA": "Italy", "JAM": "Jamaica", "JOR": "Jordan", "JPN": "Japan", "KAZ": "Kazakhstan", "KEN": "Kenya",
    "KGZ": "Kyrgyzstan", "KHM": "Cambodia", "KNA": "St. Kitts and Nevis", "KOR": "South Korea", "KWT": "Kuwait",
    "LAO": "Laos", "LBN": "Lebanon", "LBR": "Liberia", "LBY": "Libya", "LCA": "St. Lucia", "LKA": "Sri Lanka",
    "LTU": "Lithuania", "LUX": "Luxembourg", "LVA": "Latvia", "MAC": "Macao", "MAR": "Morocco", "MDA": "Moldova",
    "MDG": "Madagascar", "MDV": "Maldives", "MEX": "Mexico", "MKD": "North Macedonia", "MLI": "Mali",
    "MLT": "Malta", "MMR": "Myanmar", "MNE": "Montenegro", "MNG": "Mongolia", "MOZ": "Mozambique",
    "MRT": "Mauritania", "MSR": "Montserrat", "MUS": "Mauritius", "MWI": "Malawi", "MYS": "Malaysia",
    "NAM": "Namibia", "NER": "Niger", "NGA": "Nigeria", "NIC": "Nicaragua", "NLD": "Netherlands", "NOR": "Norway",
    "NPL": "Nepal", "NRU": "Nauru", "NZL": "New Zealand", "OMN": "Oman", "PAK": "Pakistan", "PAN": "Panama",
    "PER": "Peru", "PHL": "Philippines", "PLW": "Palau", "PNG": "Papua New Guinea", "POL": "Poland",
    "PRT": "Portugal", "PRY": "Paraguay", "QAT": "Qatar", "ROU": "Romania", "RUS": "Russia", "RWA": "Rwanda",
    "SAU": "Saudi Arabia", "SEN": "Senegal", "SGP": "Singapore", "SLB": "Solomon Islands", "SLE": "Sierra Leone",
    "SLV": "El Salvador", "SRB": "Serbia", "STP": "São Tomé and Príncipe", "SUR": "Suriname", "SVK": "Slovakia",
    "SVN": "Slovenia", "SWE": "Sweden", "SWZ": "Eswatini", "SYC": "Seychelles", "TCA": "Turks and Caicos Islands",
    "TCD": "Chad", "THA": "Thailand", "TJK": "Tajikistan", "TKM": "Turkmenistan", "TON": "Tonga",
    "TTO": "Trinidad and Tobago", "TUN": "Tunisia", "TUR": "Türkiye", "TWN": "Taiwan", "TZA": "Tanzania",
    "UGA": "Uganda", "UKR": "Ukraine", "URY": "Uruguay", "USA": "United States", "UZB": "Uzbekistan",
    "VCT": "St. Vincent and the Grenadines", "VEN": "Venezuela", "VGB": "British Virgin Islands",
    "VNM": "Vietnam", "VUT": "Vanuatu", "XKS": "Kosovo", "YEM": "Yemen", "ZAF": "South Africa", "ZMB": "Zambia",
    "ZWE": "Zimbabwe",
}


# Two-letter code -> three-letter code, for every country above.
ALPHA2 = {
    "AF": "AFG", "AO": "AGO", "AI": "AIA", "AL": "ALB", "AE": "ARE", "AR": "ARG", "AM": "ARM", "AG": "ATG",
    "AU": "AUS", "AT": "AUT", "AZ": "AZE", "BE": "BEL", "BJ": "BEN", "BF": "BFA", "BG": "BGR", "BH": "BHR",
    "BS": "BHS", "BA": "BIH", "BY": "BLR", "BZ": "BLZ", "BM": "BMU", "BO": "BOL", "BR": "BRA", "BB": "BRB",
    "BN": "BRN", "BT": "BTN", "BW": "BWA", "CA": "CAN", "CH": "CHE", "CL": "CHL", "CN": "CHN", "CI": "CIV",
    "CM": "CMR", "CD": "COD", "CG": "COG", "CO": "COL", "CV": "CPV", "CR": "CRI", "KY": "CYM", "CY": "CYP",
    "CZ": "CZE", "DE": "DEU", "DM": "DMA", "DK": "DNK", "DO": "DOM", "DZ": "DZA", "EC": "ECU", "EG": "EGY",
    "ES": "ESP", "EE": "EST", "FI": "FIN", "FJ": "FJI", "FR": "FRA", "FM": "FSM", "GA": "GAB", "GB": "GBR",
    "GE": "GEO", "GH": "GHA", "GM": "GMB", "GW": "GNB", "GR": "GRC", "GD": "GRD", "GT": "GTM", "GY": "GUY",
    "HK": "HKG", "HN": "HND", "HR": "HRV", "HU": "HUN", "ID": "IDN", "IN": "IND", "IE": "IRL", "IQ": "IRQ",
    "IS": "ISL", "IL": "ISR", "IT": "ITA", "JM": "JAM", "JO": "JOR", "JP": "JPN", "KZ": "KAZ", "KE": "KEN",
    "KG": "KGZ", "KH": "KHM", "KN": "KNA", "KR": "KOR", "KW": "KWT", "LA": "LAO", "LB": "LBN", "LR": "LBR",
    "LY": "LBY", "LC": "LCA", "LK": "LKA", "LT": "LTU", "LU": "LUX", "LV": "LVA", "MO": "MAC", "MA": "MAR",
    "MD": "MDA", "MG": "MDG", "MV": "MDV", "MX": "MEX", "MK": "MKD", "ML": "MLI", "MT": "MLT", "MM": "MMR",
    "ME": "MNE", "MN": "MNG", "MZ": "MOZ", "MR": "MRT", "MS": "MSR", "MU": "MUS", "MW": "MWI", "MY": "MYS",
    "NA": "NAM", "NE": "NER", "NG": "NGA", "NI": "NIC", "NL": "NLD", "NO": "NOR", "NP": "NPL", "NR": "NRU",
    "NZ": "NZL", "OM": "OMN", "PK": "PAK", "PA": "PAN", "PE": "PER", "PH": "PHL", "PW": "PLW", "PG": "PNG",
    "PL": "POL", "PT": "PRT", "PY": "PRY", "QA": "QAT", "RO": "ROU", "RU": "RUS", "RW": "RWA", "SA": "SAU",
    "SN": "SEN", "SG": "SGP", "SB": "SLB", "SL": "SLE", "SV": "SLV", "RS": "SRB", "ST": "STP", "SR": "SUR",
    "SK": "SVK", "SI": "SVN", "SE": "SWE", "SZ": "SWZ", "SC": "SYC", "TC": "TCA", "TD": "TCD", "TH": "THA",
    "TJ": "TJK", "TM": "TKM", "TO": "TON", "TT": "TTO", "TN": "TUN", "TR": "TUR", "TW": "TWN", "TZ": "TZA",
    "UG": "UGA", "UA": "UKR", "UY": "URY", "US": "USA", "UZ": "UZB", "VC": "VCT", "VE": "VEN", "VG": "VGB",
    "VN": "VNM", "VU": "VUT", "XK": "XKS", "YE": "YEM", "ZA": "ZAF", "ZM": "ZMB", "ZW": "ZWE",
}

# Places Google Play reports that the App Store list above doesn't have.
OTHER_ALPHA2 = {
    "AD": "Andorra", "AW": "Aruba", "BD": "Bangladesh", "BI": "Burundi", "BL": "St. Barthélemy",
    "BQ": "Caribbean Netherlands", "CF": "Central African Republic", "CU": "Cuba", "CW": "Curaçao",
    "DJ": "Djibouti", "ER": "Eritrea", "ET": "Ethiopia", "FO": "Faroe Islands", "GF": "French Guiana",
    "GG": "Guernsey", "GI": "Gibraltar", "GL": "Greenland", "GN": "Guinea", "GP": "Guadeloupe",
    "GQ": "Equatorial Guinea", "GU": "Guam", "HT": "Haiti", "IM": "Isle of Man", "IR": "Iran", "JE": "Jersey",
    "KI": "Kiribati", "KM": "Comoros", "LI": "Liechtenstein", "LS": "Lesotho", "MC": "Monaco", "MF": "St. Martin",
    "MH": "Marshall Islands", "MQ": "Martinique", "NC": "New Caledonia", "PF": "French Polynesia",
    "PR": "Puerto Rico", "PS": "Palestinian Territories", "RE": "Réunion", "SD": "Sudan", "SM": "San Marino",
    "SO": "Somalia", "SS": "South Sudan", "SX": "Sint Maarten", "SY": "Syria", "TG": "Togo", "TL": "Timor-Leste",
    "TV": "Tuvalu", "VI": "U.S. Virgin Islands", "WS": "Samoa", "YT": "Mayotte",
}


def name(code: str | None) -> str:
    """'SVK' or 'SK' -> 'Slovakia'; a code not listed is shown as it is."""
    key = (code or "").upper()
    if len(key) == 2:
        return NAMES[ALPHA2[key]] if key in ALPHA2 else OTHER_ALPHA2.get(key, code or "")
    return NAMES.get(key, code or "")


LANGUAGES = {
    "ar": "Arabic", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan", "cs": "Czech", "da": "Danish",
    "de": "German", "el": "Greek", "en": "English", "es": "Spanish", "et": "Estonian", "fa": "Persian",
    "fi": "Finnish", "fil": "Filipino", "fr": "French", "he": "Hebrew", "hi": "Hindi", "hr": "Croatian",
    "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "iw": "Hebrew", "ja": "Japanese", "ko": "Korean",
    "lt": "Lithuanian", "lv": "Latvian", "ms": "Malay", "nb": "Norwegian", "nl": "Dutch", "no": "Norwegian",
    "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sk": "Slovak", "sl": "Slovenian",
    "sr": "Serbian", "sv": "Swedish", "sw": "Swahili", "ta": "Tamil", "th": "Thai", "tl": "Filipino",
    "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese",
}


def language(code: str | None) -> str:
    """'de' or 'pt_BR' -> 'German' / 'Portuguese'; a code not listed is shown as it is."""
    base = (code or "").replace("_", "-").split("-")[0].lower()
    return LANGUAGES.get(base, code or "")
