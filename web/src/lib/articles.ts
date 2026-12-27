// 寄り道（/articles/）の一覧。本文は articles/<slug>.astro に書き、pages/articles/[slug].astro がページにする。
// 公開日（published）が来ていない記事は、ページも一覧も作らない。先にマージしておき、公開日の朝のビルドで出す（設計変更記録 #157）。
// 数値は本文に直接書かず、公開データから出す（components/ArticleValue.astro・ArticleRanking.astro）。
// 本文で名前を挙げた地域は ArticleRanking の expect に入れ、実データで表に出ないときはビルドを止める（設計変更記録 #126）。

/**
 * 記事のテーマ（設計変更記録 #232）。一覧の札・記事の末尾の「あわせて読みたい」・トップページの入口に使う。
 * 指標のジャンル（lib/genres.ts）とは別に、記事の数が偏らないように分けたもの。記事を足すときに1つ選ぶ
 */
export const ARTICLE_THEMES = [
  { id: "population", name: "人口" },
  { id: "life", name: "暮らしと家族" },
  { id: "money", name: "お金と仕事" },
  { id: "land", name: "地形と自然" },
  { id: "travel", name: "観光と交通" },
  { id: "reading", name: "データの読み方" },
] as const;
export type ArticleThemeId = (typeof ARTICLE_THEMES)[number]["id"];

export interface Article {
  slug: string;
  title: string;
  /** 一覧と検索結果の説明文 */
  description: string;
  /** 公開日・更新日（YYYY-MM-DD） */
  published: string;
  updated?: string;
  /** テーマ（ARTICLE_THEMES の id） */
  theme: ArticleThemeId;
  /** 主に使った指標（一覧の見出しの下に並べる） */
  indicators: string[];
  /** 記事の地図の画像に使う指標（ないときは indicators の最初。設計変更記録 #142） */
  mapIndicator?: string;
  /** 「データを地図で見る」の行き先（ないときは地図の画像と同じ。画像と違う指標・時点を見せたいとき。設計変更記録 #157） */
  mapHref?: string;
  /** 広告（楽天アフィリエイト）のリンクを置く記事。冒頭に「広告を含みます」を出す（設計変更記録 #189） */
  affiliate?: boolean;
}

export const ARTICLES: Article[] = [
  {
    slug: "land-price-top",
    title: "県庁所在地より地価が高いまちはどこ？：都道府県の地価の最高地点",
    description: "2026年の地価公示で、県庁所在地のどの地点よりも地価が高い地点のある9つのまちを紹介します。群馬県高崎市や三重県伊勢市のおはらい町のほか、47都道府県の最高地点も一覧で見られます。",
    published: "2027-01-08",
    theme: "money",
    indicators: ["land_price_commercial", "population_total"],
    mapHref: "/map/?lp=land-10202-005-001",
  },
  {
    slug: "setagaya-prefectures",
    title: "世田谷区より人口が少ない県はいくつ？：2025年国勢調査の人口ランキング",
    description: "2025年国勢調査で、世田谷区の人口は95万4,737人。これより人口が少ない県の数を、2010年からの移り変わりと一緒に数えます。県より人口の多いほかの区や、38の府県を上回る横浜市も見ます。",
    published: "2027-01-06",
    theme: "population",
    indicators: ["population_total"],
    mapHref: "/map/?i=population_total&p=2025-10-01&a=muni-13112&l=municipality",
  },
  {
    slug: "airport-passengers",
    title: "羽田の次に人が乗り降りする空港はどこ？：空港の乗降客数ランキング",
    description: "国土交通省の2025年の表で、飛行機に乗った人と降りた人の数を空港ごとに比べます。国内線だけ・国際線だけの順位、20位以内に入る石垣・宮古の島の空港、2019年より増えた空港も見ます。",
    published: "2027-01-04",
    theme: "travel",
    // 空港の乗降客数は地図に重ねる空港の点で、色分けの指標ではないので、記事の地図の画像はない。「データを地図で見る」は羽田空港を選んだ地図
    indicators: [],
    mapHref: "/map/?ap=airport-681ee300",
  },
  {
    slug: "january-sunshine",
    title: "1月に最も日が照るまちはどこ？：1月の日照時間の平年値ランキング",
    description: "気象庁の平年値で、1月の日照時間を観測所ごとに比べます。1位は群馬県の桐生で223時間、上位13のうち12は関東地方です。冬の関東が晴れる理由、都道府県庁のある市、最も短い酸ケ湯も見ます。",
    published: "2027-01-01",
    theme: "land",
    // 天気の平年値は地図に重ねる観測所の点で、色分けの指標ではないので、記事の地図の画像はない。「データを地図で見る」は桐生を選んだ日照時間の地図
    indicators: [],
    mapHref: "/map/?ws=wx-42266&wx=sunshine_normal",
  },
  {
    slug: "high-rise-households-2025",
    title: "高層マンションに住む世帯が多いまちはどこ？：11階建以上に住む世帯の割合ランキング",
    description: "2025年国勢調査で、11階建以上の共同住宅に住む世帯の割合が最も高いのは東京都中央区の70.8%。都道府県では大阪府が東京都を上回って1位です。5年で上がったまちや、区でないまちの1位の湯沢町も見ます。",
    published: "2026-12-31",
    theme: "life",
    indicators: ["high_rise_household_share"],
    mapHref: "/map/?i=high_rise_household_share&p=2025-10-01&a=muni-13102&l=municipality",
  },
  {
    slug: "recycling-rate",
    title: "ごみのリサイクル率が最も高いまちはどこ？：リサイクル率の市区町村ランキング",
    description: "2024年度のごみのリサイクル率は、埼玉県日高市の99.8%が全国1位。燃やすごみをセメントの原料にしています。3位の美祢市、都道府県1位の岡山県、1人1日あたりのごみが最も少ない京都府も見ます。",
    published: "2026-12-30",
    theme: "life",
    indicators: ["recycling_rate", "waste_per_person_day"],
    mapHref: "/map/?i=recycling_rate&p=2024-04-01&a=muni-11242&l=municipality",
  },
  {
    slug: "michi-no-eki",
    title: "道の駅が最も多いまちはどこ？：道の駅の数の市区町村・都道府県ランキング",
    description: "全国1,234か所の道の駅（2026年9月）を市区町村ごとに数えると、千葉県南房総市と岐阜県の高山市・郡上市が8か所で1位。都道府県では北海道が128か所です。1993年の最初の登録から続く駅も見ます。",
    published: "2026-12-29",
    theme: "travel",
    indicators: ["roadside_stations"],
    mapHref: "/map/?i=roadside_stations&p=2026-09-04&a=muni-21203&l=municipality",
  },
  {
    slug: "owner-occupied-2025",
    title: "持ち家に住む世帯が最も多いまちはどこ？：持ち家率の市区町村ランキング（2025年）",
    description: "2025年国勢調査で、持ち家に住む世帯の割合が最も高いのは大阪府豊能町の97.1%、最も低いのは大阪市浪速区の11.3%で、どちらも大阪府です。民営の借家の割合と、都道府県の順位も見ます。",
    published: "2026-12-28",
    theme: "life",
    indicators: ["owner_occupied_share", "private_rented_share"],
    mapHref: "/map/?i=owner_occupied_share&p=2025-10-01&a=muni-27321&l=municipality",
  },
  {
    slug: "child-woman-ratio-2025",
    title: "小さな子どもが多いまちはどこ？：2025年国勢調査の子ども女性比ランキング",
    description: "15〜49歳の女性100人あたりの0〜4歳の子どもの数（子ども女性比）は、沖縄県北大東村の36.8人が1位。上位10のうち9は沖縄県と奄美群島の町村です。都道府県の順位や2020年より上がったまちも見ます。",
    published: "2026-12-27",
    theme: "population",
    indicators: ["child_woman_ratio"],
    mapHref: "/map/?i=child_woman_ratio&p=2025-10-01&a=muni-47358&l=municipality",
  },
  {
    slug: "preservation-districts",
    title: "古い町並みが最も多いまちはどこ？：重要伝統的建造物群保存地区の数ランキング",
    description: "昔の町並みを国が選ぶ重要伝統的建造物群保存地区は、石川県金沢市・山口県萩市と、区を合わせた京都市が4地区で最多です。都道府県では石川県と長野県が8地区。最初の選定から50年の美保関まで見ます。",
    published: "2026-12-25",
    theme: "travel",
    indicators: ["preservation_districts"],
    mapHref: "/map/?i=preservation_districts&a=muni-17201&l=municipality",
  },
  {
    slug: "households-increase-2025",
    title: "人口が減っても世帯が増えた都道府県はいくつ？：2025年国勢調査の世帯数ランキング",
    description: "2025年国勢調査で世帯の数が2020年より増えた都道府県は33。人口も増えたのは東京都だけで、32府県は人口が減っても世帯が増えました。増え方1位の沖縄県、人口が7%減った山形県、世帯の人数が増えた13市区町村も見ます。",
    published: "2026-12-23",
    theme: "life",
    indicators: ["households_total", "persons_per_household"],
    mapIndicator: "persons_per_household",
    mapHref: "/map/?i=households_total&p=2025-10-01&a=pref-47&l=prefecture",
  },
  {
    slug: "aging-rate-decline-2025",
    title: "高齢化率が5年前より下がったまちはどこ？：2025年国勢調査の65歳以上の割合",
    description: "65歳以上の割合（高齢化率）が2020年より下がった市区町村は182でした（2025年国勢調査）。都道府県では大阪府だけが下がりました。1位の和歌山県北山村、人口が増えた北海道長万部町、大阪市の区を見ます。",
    published: "2026-12-21",
    theme: "population",
    indicators: ["aged_65_plus_share", "population_change_rate"],
    mapHref: "/map/?i=aged_65_plus_share&p=2025-10-01&a=muni-30427&l=municipality",
  },
  {
    slug: "flattest-prefecture",
    title: "日本一平らな県はどこ？：平らな土地の割合の都道府県ランキング",
    description: "傾きが3度未満の平らな土地の割合を都道府県で比べます。1位は埼玉県で、2位の茨城県とはわずかな差。傾きの平均では茨城県が1位、標高が最も低いのは千葉県です。平らな土地が少ない高知県や、東京都の利島村も見ます。",
    published: "2026-12-18",
    theme: "land",
    indicators: ["slope_flat_share", "slope_mean"],
    mapHref: "/map/?i=slope_flat_share&p=2026-10-01&a=pref-11&l=prefecture",
  },
  {
    slug: "town-population-growth-2025",
    title: "5年で人口が1万人になった町丁目はどこ？：2025年国勢調査の町丁目の人口増加ランキング",
    description: "2025年国勢調査の町丁目の人口を2020年と比べ、増えた人数の順に並べます。1位は選手村の跡に晴海フラッグができた東京都中央区の晴海五丁目、2位は幕張ベイパークのある千葉市美浜区の若葉三丁目。上位10はすべて東京圏です。",
    published: "2026-12-16",
    theme: "population",
    indicators: ["population_total", "population_change_rate"],
    mapIndicator: "population_change_rate",
    mapHref: "/map/?i=population_total&p=2025-10-01&a=area-13102038005&l=small_area",
  },
  {
    slug: "children-share-rise",
    title: "子どもの割合が5年前より上がったまちはどこ？：2025年国勢調査の15歳未満の割合",
    description: "15歳未満の子どもの割合が2020年より上がった市区町村は、全国で81だけでした（2025年国勢調査）。1位は町に学校が戻った福島県大熊町、人口5,000人以上では北海道南幌町。国分寺市・明石市など人口10万人以上の8つの市区も見ます。",
    published: "2026-12-14",
    theme: "life",
    indicators: ["children_0_14_share", "child_woman_ratio"],
    mapHref: "/map/?i=children_0_14_share&p=2025-10-01&a=muni-01423&l=municipality",
  },
  {
    slug: "commute-bus",
    title: "バスで通勤・通学する人がいちばん多いまちは？：乗合バスの利用率ランキング",
    description: "通勤・通学に乗合バスを使う人の割合（2020年国勢調査）を市区町村で比べます。1位は町内に鉄道の駅がない神奈川県葉山町。上位に多い横浜市の区、坂の多い長崎市、福岡市・札幌市・京都市の区も見ます。",
    published: "2026-12-11",
    theme: "travel",
    indicators: ["commute_bus_share", "commute_rail_share"],
    mapHref: "/map/?i=commute_bus_share&p=2020-10-01&a=muni-14301&l=municipality",
  },
  {
    slug: "in-migration-rate",
    title: "1年で住民の4割が引っ越してくるまちはどこ？：転入率の市区町村ランキング",
    description: "2025年の1年間の転入者が、年の初めの人口の何%にあたるかを市区町村で比べます。1位は4割を超えた北海道赤井川村、2位は占冠村、3位は長野県川上村。スキー場のまちや高原野菜の村で、住民が大きく入れ替わるわけも見ます。",
    published: "2026-12-09",
    theme: "population",
    indicators: ["in_migration_rate", "out_migration_rate"],
    mapHref: "/map/?i=in_migration_rate&p=2025-01-01&a=muni-01409&l=municipality",
  },
  {
    slug: "natural-change-2025",
    title: "生まれる人が亡くなる人より多いまちはどこ？：自然増減の市区町村ランキング",
    description: "2025年の1年間に、生まれた人が亡くなった人より多かった市区町村は、全国で29だけでした。1位の東京都中央区などの都心の区、沖縄県のまち、愛知県長久手市や滋賀県栗東市のような大都市の近くのまちを見ます。",
    published: "2026-12-07",
    theme: "population",
    indicators: ["juki_natural_change", "juki_births"],
    mapHref: "/map/?i=juki_natural_change&p=2025-01-01&a=muni-13102&l=municipality",
  },
  {
    slug: "aerial-photos-building-land",
    title: "田んぼや塩田が街になったまちはどこ？：昔と今の航空写真と建物用地の割合",
    description: "陸地に占める建物用地の割合が1976年度から2021年度に最も増えた市区町村を、昔と今の航空写真で見比べます。1位は田んぼの多かった岐阜県岐南町、2位は海を埋め立てた千葉県浦安市。塩田の跡の香川県宇多津町、多摩ニュータウンも。",
    published: "2026-12-04",
    theme: "land",
    indicators: ["land_use_building_share", "land_use_paddy_share"],
    mapHref: "/map/?i=land_use_building_share&p=2021-04-01&a=muni-21302&l=municipality",
  },
  {
    slug: "land-price-rise",
    title: "地価が5年で3倍になったまちはどこ？：地価公示の上昇率ランキング",
    description: "地価公示（2026年1月1日）の価格を、同じ地点の2021年の価格と比べます。商業地で3倍を超えた北海道千歳市の3地点、半導体の工場が進出した熊本県菊陽町、住宅地の1位の富良野市・2位の白馬村なども見ます。",
    published: "2026-12-02",
    theme: "money",
    indicators: ["land_price_commercial", "land_price_residential"],
    mapHref: "/map/?lp=land-01224-005-004",
  },
  {
    slug: "furusato-prefecture",
    title: "1人あたり日本一の県はどこ？：ふるさと納税の都道府県ランキング",
    description: "2025年度のふるさと納税の受入額を、県と県内の市町村の合計で住民1人あたりにして比べます。1位の山梨県で多く集めるまち、宮崎県の都城市・佐賀県の上峰町、合計では1位の北海道が1人あたりでは何位かも見ます。",
    published: "2026-11-30",
    theme: "money",
    indicators: ["furusato_amount_per_capita", "furusato_amount"],
    mapHref: "/map/?i=furusato_amount_per_capita&p=2025-04-01&a=pref-19&l=prefecture",
    affiliate: true,
  },
  {
    slug: "water-fee",
    title: "水道料金が安いまちはどこ？：家庭用の水道料金の市区町村ランキング",
    description: "家庭で1か月に20m³の水道水を使ったときの料金（2024年度）を、市区町村ごとに比べます。1,000円未満の4つのまち、市で最も安い市、人口の多い市や政令指定都市で安い市、料金の高いまちが多い地域も見ます。",
    published: "2026-11-27",
    theme: "life",
    indicators: ["water_fee_household"],
    mapHref: "/map/?i=water_fee_household&p=2024-04-01&a=muni-19443&l=municipality",
  },
  {
    slug: "port-passengers",
    title: "日本一、人が乗り降りする港はどこ？：港の乗降人員ランキング",
    description: "国土交通省の港湾統計（2024年）で、船に乗った人と降りた人の数を港ごとに比べます。1位の港と2位の差、上位に入る島へ渡る港、東京港・横浜港の順位、外国航路の多い港、2020年からの増え方も見ます。",
    published: "2026-11-25",
    theme: "travel",
    // 港の乗降人員は地図に重ねる港の点で、色分けの指標ではないので、記事の地図の画像はない。「データを地図で見る」は厳島港を選んだ地図
    indicators: [],
    mapHref: "/map/?pt=port-34-5f00d14e",
  },
  {
    slug: "private-junior-high",
    title: "私立中学への進学率が高い市区町村はどこ？：東京都の小学校卒業者の進学先",
    description: "東京都の公立小学校を2025年3月に卒業した子どもの進学先を、市区町村ごとに比べます。私立中学への進学率が4割を超える4つの区、市の1位、国立や都外へ進む割合、都道府県別の私立中学校の生徒割合も見ます。",
    published: "2026-11-23",
    theme: "life",
    indicators: ["jhs_progress_private", "jhs_progress_national", "jhs_students_private"],
    mapHref: "/map/?i=jhs_progress_private&p=2025-03-31&a=muni-13105&l=municipality",
  },
  {
    slug: "snowfall-normals",
    title: "雪が1年に17m降る場所はどこ？：降雪量・最深積雪の平年値ランキング",
    description: "気象庁の平年値（1991〜2020年）で、雪がたくさん降る場所と深く積もる場所を観測所ごとに比べます。1年の降雪量が17mを超える観測所、積もる深さの1位、平地で2mを超える所、都道府県庁のある市も見ます。",
    published: "2026-11-20",
    theme: "land",
    // 天気の平年値は地図に重ねる観測所の点で、色分けの指標ではないので、記事の地図の画像はない。「データを地図で見る」は酸ケ湯を選んだ地図
    indicators: [],
    mapHref: "/map/?ws=wx-31482&wx=snowfall_normal",
  },
  {
    slug: "total-fertility-rate",
    title: "出生率が高い市区町村：合計特殊出生率の市区町村ランキング",
    description: "厚生労働省の2018〜2022年の合計特殊出生率で、出生率が高い市区町村を見ます。1位の徳之島町をはじめ2.0以上の11市町村、過去4回の1位、市と人口20万人以上の市区町村、都道府県の順位も見ます。",
    published: "2026-11-18",
    theme: "life",
    indicators: ["total_fertility_rate"],
    mapHref: "/map/?i=total_fertility_rate&p=2018-01-01&a=muni-46530&l=municipality",
  },
  {
    slug: "slope-building",
    title: "坂の多いまちはどこ？：建物用地の平均傾斜の市区町村ランキング",
    description: "家や店などが建つ土地（建物用地）の地面の傾きの平均で、坂の多いまちを比べます。1位の山あいの村、市の1位の熱海市、大きな市の1位の長崎市、都道府県の順位、地面全体の傾きとの違いも見ます。",
    published: "2026-11-16",
    theme: "land",
    indicators: ["slope_building_mean", "slope_building_steep_share", "slope_mean"],
    mapHref: "/map/?i=slope_building_mean&p=2021-04-01&a=muni-39364&l=municipality",
  },
  {
    slug: "life-expectancy",
    title: "平均寿命の長い都道府県・市区町村はどこ？",
    description: "厚生労働省の生命表（2020年）で、平均寿命の長い都道府県と市区町村を男女別に見ます。都道府県の1位の移り変わり、男女とも1位になった市区町村、上位に多い長野県の町村、2015年からの延びも見ます。",
    published: "2026-11-13",
    theme: "life",
    indicators: ["life_expectancy_male", "life_expectancy_female"],
    mapHref: "/map/?i=life_expectancy_male&p=2020-01-01&a=muni-14137&l=municipality",
  },
  {
    slug: "inbound-guest-share",
    title: "宿泊者の半分以上が外国人の都道府県はどこ？：延べ宿泊者に占める外国人の割合",
    description: "観光庁の宿泊旅行統計調査（2025年）で、ホテル・旅館の延べ宿泊者に占める外国人の割合を都道府県で比べます。半分を超えたのはどこか、コロナ禍の前からの移り変わり、日本人の宿泊者の増減も見ます。",
    published: "2026-11-11",
    theme: "travel",
    // 都道府県の値だけの指標なので、記事の地図の画像は都道府県別の図になる（#185）
    indicators: ["inbound_guest_share", "inbound_guest_nights", "guest_nights_japanese"],
    mapHref: "/map/?i=inbound_guest_share&p=2025-01-01&a=pref-13&l=prefecture",
  },
  {
    slug: "manufacturing-share",
    title: "働く人の7割が工場で働く町：製造業で働く人の割合ランキング",
    description: "経済センサス（2021年）で、働く人のうち製造業の事業所で働く人の割合を市区町村ごとに比べます。7割を超える3つの町村、市の1位、人数が最も多い豊田市とトヨタ町、出荷額、都道府県の順位も見ます。",
    published: "2026-11-09",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["employees_manufacturing_share", "employees_manufacturing", "manufacturing_shipments"],
    mapHref: "/map/?i=employees_manufacturing_share&p=2021-06-01&a=muni-20521&l=municipality",
  },
  {
    slug: "agri-output-2024",
    title: "農業産出額の日本一は北海道でも九州でもない：市町村ランキング",
    description: "2024年の市町村別の農業産出額で1位になったのは、北海道でも九州でもないまちでした。6年ぶりに入れ替わった1位と2位の宮崎県都城市の違い、米・野菜・果実・畜産それぞれの1位、都道府県の順位も見ます。",
    published: "2026-11-06",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["agri_output", "agri_output_vegetables", "agri_output_livestock", "agri_output_rice", "agri_output_fruits"],
    mapHref: "/map/?i=agri_output&p=2024-01-01&a=muni-23231&l=municipality",
    affiliate: true,
  },
  {
    slug: "households-with-children",
    title: "いちばん小さい村は子育て世帯の割合1位：子どものいる世帯の割合",
    description: "2025年国勢調査で、18歳未満の子どもがいる世帯の割合を市区町村と都道府県で比べます。1位は面積が日本一小さい村で、上位には大きな市のとなりのまちが並びます。人で数えた15歳未満の割合との違いも見ます。",
    published: "2026-11-04",
    updated: "2026-11-11",
    theme: "life",
    indicators: ["households_with_children_share", "children_0_14_share"],
    mapHref: "/map/?i=households_with_children_share&p=2025-10-01&a=muni-16321&l=municipality",
  },
  {
    slug: "street-trees-ginkgo",
    title: "都道のイチョウが最も多い区はどこ？：東京の街路樹の本数",
    description: "東京都が公開している都道の街路樹のデータで、都の木イチョウの本数を市区町村ごとに数えます。イチョウが最も多い区、街路樹の4割以上がイチョウの市、町丁目で見た多い場所、ケヤキやサクラが多いまちも見ます。",
    published: "2026-11-02",
    updated: "2026-11-11",
    theme: "land",
    // 東京都だけの指標なので、記事の地図の画像は東京都の形に合わせた図になる（#168）
    indicators: ["street_trees_ginkgo", "street_trees", "street_trees_zelkova", "street_trees_cherry", "street_tree_species"],
    mapHref: "/map/?i=street_trees_ginkgo&p=2026-04-01&a=muni-13105&l=municipality",
  },
  {
    slug: "cultural-properties",
    title: "国宝・重要文化財の建造物：京都・奈良の次は大津市",
    description: "国宝・重要文化財の建造物を市区町村ごとに数えると、京都市・奈良市の次は滋賀県大津市です。登録有形文化財が最も多い愛知県犬山市、史跡の多い鎌倉市など、文化財の多いまちを、それぞれの上位10位の表で見ます。",
    published: "2026-10-30",
    updated: "2026-11-11",
    theme: "travel",
    indicators: ["important_cultural_buildings", "registered_cultural_buildings", "historic_sites"],
    mapHref: "/map/?i=important_cultural_buildings&a=muni-25201&l=municipality",
  },
  {
    slug: "lodging-hakuba",
    title: "旅館・ホテルが最も多い白馬村：宿と温泉のまち",
    description: "2021年の経済センサスで、旅館・ホテルの数が最も多い市区町村は長野県白馬村（381事業所）です。簡易宿所の多いまち、入湯税の多い温泉地（1位は箱根町）、働く人の半分近くが宿で働くまちを、上位の表で見ます。",
    published: "2026-10-28",
    updated: "2026-11-11",
    theme: "travel",
    indicators: ["ryokan_hotels", "simple_lodgings", "onsen_tax", "accommodation_employees"],
    mapHref: "/map/?i=ryokan_hotels&p=2021-06-01&a=muni-20485&l=municipality",
  },
  {
    slug: "stations-2019-2024",
    title: "急増したのは、あのテーマパークの駅：コロナ禍前より利用が増えた駅",
    description: "コロナ禍前の2019年度と2024年度の駅の乗降客数を比べます。多くの駅はまだ戻っていませんが、愛・地球博記念公園駅や河口湖駅、新幹線が延びた敦賀駅などは大きく増えています。",
    published: "2026-10-26",
    updated: "2026-11-11",
    theme: "travel",
    // 駅の乗降客数は地図に重ねる点で、色分けの指標ではないので、記事の地図の画像はない。「データを地図で見る」は駅を選んだ地図
    indicators: [],
    mapHref: "/map/?s=station-005422-9745e8",
  },
  {
    slug: "population-1920-2025",
    title: "100年前より人口が少ない県：1920年と2025年の都道府県の人口",
    description: "第1回国勢調査の1920年と2025年の人口を都道府県で比べます。100年で約7倍になった県がある一方、1920年より人口が少ない県もあります。人口がいちばん多かった年や順位の移り変わりも見ます。",
    published: "2026-10-23",
    updated: "2026-11-11",
    theme: "population",
    indicators: ["population_history", "population_total"],
    // 「人口（1920年からの推移）」は都道府県の値だけなので、記事の地図の画像は市区町村の人口（2025年）にする
    mapIndicator: "population_total",
    mapHref: "/map/?i=population_history&p=1920-10-01",
  },
  {
    slug: "area-largest-smallest",
    title: "日本一広い市・小さい市・小さい村：市区町村の面積ランキング",
    description: "市区町村の面積ランキング。日本一広い市は東京都とほぼ同じ広さの岐阜県高山市（2,177.61km²）、いちばん小さい市は埼玉県蕨市（5.11km²）。広い・小さい上位10位と町・村の1位、都道府県の順位も表で紹介。",
    published: "2026-10-17",
    updated: "2026-11-11",
    theme: "land",
    indicators: ["area", "population_density"],
  },
  {
    slug: "fiscal-strength",
    title: "財政力指数1位は○○村？：財政力指数のランキング",
    description: "財政力指数（2024年度）の市町村ランキング。1以上の市町村は全国の1割に満たず、1位は1.99です。上位15位と、1以上の全市町村の表で、工場・発電所・空港のあるまちや別荘地など、どんなまちが並ぶかを見ます。",
    published: "2026-10-17",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["fiscal_strength_index", "taxable_income_per_taxpayer"],
  },
  {
    slug: "population-growth-2010-2025",
    title: "人口が増え続けるまちはどこ？：2010〜2025年の市区町村ランキング",
    description: "2010・2015・2020・2025年の国勢調査で毎回人口が増えた市区町村は、全国の1割ほどです。大都市の中心部、新しい鉄道沿いの郊外、大きな都市に近いまち、沖縄県の町村など、増え続けたまちを増加率の上位の表で見ます。",
    published: "2026-10-17",
    updated: "2026-11-11",
    theme: "population",
    indicators: ["population_total", "population_change_rate"],
    mapIndicator: "population_change_rate",
  },
  {
    slug: "elevation",
    title: "平均標高がマイナスの村はどこ？：市区町村の平均標高ランキング",
    description: "市区町村の平均標高ランキング。1位は長野県川上村（1,624.6m）で、平均が海面より低いまちも4つあります。高い・低い上位10位と高低差の大きいまち、都道府県の上位・下位5位（1位は長野県）を表で紹介。",
    published: "2026-10-17",
    updated: "2026-11-11",
    theme: "land",
    indicators: ["elevation_mean", "elevation_range"],
  },
  {
    slug: "paddy-bamboo",
    title: "8割近くが田んぼの町はどこ？：田んぼ・竹林の割合が高い市区町村",
    description: "田の割合（2021年度の土地利用）と竹林の割合（植生図）が高い市区町村の上位10位。田の1位は79.8%の町、竹林の1位は山口県周防大島町（17.3%）です。都道府県の上位5位（田は佐賀県、竹林は山口県が1位）も紹介。",
    published: "2026-10-17",
    updated: "2026-11-11",
    theme: "land",
    indicators: ["land_use_paddy_share", "vegetation_bamboo_share"],
  },
  {
    slug: "population-change-2025",
    title: "人口が増えた都道府県は1つだけ：2025年国勢調査の人口増減ランキング",
    description: "2025年国勢調査の人口増減ランキング。5年前より人口が増えた都道府県は1つだけで、市区町村の8割以上で減りました。都道府県の上位10位・下位5位と、増えた・減った市区町村の上位の表で、増えたのはどんな地域かを読みます。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "population",
    indicators: ["population_change_rate", "population_total"],
  },
  {
    slug: "daytime-population",
    title: "昼の人口が住民の17.5倍になる区：昼夜間人口比率のランキング",
    description: "昼夜間人口比率（2020年）のランキング。昼の人口が住民の17.5倍になる区から、昼に人が出ていくベッドタウンまで、高い・低い市区町村の上位10位と、都道府県の上位・下位5位を表で比べます。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "population",
    indicators: ["daytime_night_ratio", "daytime_population"],
  },
  {
    slug: "aging-rate",
    title: "65歳以上の割合（高齢化率）が高い市区町村・低い市区町村",
    description: "2025年国勢調査の高齢化率（65歳以上の割合）ランキング。1位は群馬県南牧村（68.9%）で、半分以上が65歳以上のまちは100を超えます。高い・低い市区町村の上位10位、都道府県の上位・下位5位、町丁目で見た差も紹介。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "life",
    indicators: ["aged_65_plus_share", "children_0_14_share"],
  },
  {
    slug: "commute-rail-car",
    title: "車で通う人が8割を超える県はどこ？：通勤・通学の交通手段ランキング",
    description: "2020年国勢調査の通勤・通学の交通手段ランキング。自家用車を使う人の割合は、8割を超える県から東京都の1割まで差があります。車・鉄道・自転車の割合が高い市区町村の上位6位と、都道府県の上位・下位5位を表で紹介。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["commute_car_share", "commute_rail_share", "commute_walk_share", "commute_bicycle_share"],
  },
  {
    slug: "taxable-income",
    title: "「平均年収」上位に、ほたての村？：所得の高い市区町村ランキング",
    description: "課税対象所得の納税者1人あたり額（2025年度）のランキング。1位の東京都港区は約1,810万円で、都道府県でも東京都が突出しています。市区町村と都道府県の上位10位の表と、「平均年収」として読むときの注意を紹介。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["taxable_income_per_taxpayer", "resident_tax_per_taxpayer"],
  },
  {
    slug: "foreign-residents",
    title: "割合1位は東京でも大阪でもない：外国人住民の割合が高い市区町村",
    description: "住民基本台帳（2026年1月1日現在）の外国人住民の割合ランキング。1位の村は3割を超えます。市区町村の上位10位と都道府県の上位5位の表で、リゾート地・製造業のまち・大都市の古くからの集住地という3つの背景を読みます。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "life",
    indicators: ["foreign_residents_share", "census_foreign_brazil_share", "census_foreign_korea_share"],
  },
  {
    slug: "furusato-nozei",
    title: "住民1人あたり300万円を超える町はどこ？：ふるさと納税の受入額ランキング",
    description: "ふるさと納税の受入額（2025年度）のランキング。受入額の1位は大阪府泉佐野市（約230億円）、住民1人あたりの1位は300万円を超えます。市区町村の上位10位と、県と県内の市区町村を合わせた都道府県の上位5位を表で紹介。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "money",
    indicators: ["furusato_amount", "furusato_amount_per_capita"],
    affiliate: true,
  },
  {
    slug: "vacant-houses",
    title: "空き家率70%の町、その正体は？：空き家率の市区町村ランキング",
    description: "住宅・土地統計調査（2023年）の空き家率ランキング。空き家率が7割を超える町があり、市区町村の上位には別荘地が並びます。高い・低い市区町村の上位8位と、都道府県の上位・下位5位の表で、数字の中身に注意して読みます。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "life",
    indicators: ["vacant_house_rate"],
  },
  {
    slug: "single-households",
    title: "一人暮らしが8割を超えるまちがある：一人暮らし世帯の割合ランキング",
    description: "2025年国勢調査の一人暮らし世帯の割合ランキング。東京都は一般世帯の半分を超え、市区町村では8割を超えるまちもあります。割合の高い方12位・低い方8位までの市区町村と、都道府県の上位・下位5位を表で紹介します。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "life",
    indicators: ["single_person_household_share", "persons_per_household"],
  },
  {
    slug: "reading-public-data",
    title: "公開データを地図で読むときの5つの注意",
    description: "数と割合、時点、地域の単位、値がない地域、相関と因果。統計を地図や順位で見るときに気をつけたいことを、データさんぽの実例で説明します。",
    published: "2026-10-16",
    updated: "2026-11-11",
    theme: "reading",
    indicators: [],
  },
];

export const articleBySlug = (slug: string) => ARTICLES.find((a) => a.slug === slug);

/**
 * ビルドする日（日本時間の YYYY-MM-DD）。公開前の記事を確かめるときは ARTICLES_AS_OF=2026-10-30 のように
 * その日の時点として作れる（公開のビルドでは使わない）
 */
export function articlesAsOf(now: Date = new Date()): string {
  const asOf = process.env.ARTICLES_AS_OF;
  if (asOf && /^\d{4}-\d{2}-\d{2}$/.test(asOf)) return asOf;
  return new Date(now.getTime() + 9 * 60 * 60 * 1000).toISOString().slice(0, 10);
}

/** 公開日が来た記事（ARTICLES の並びのまま）。一覧・ページ・画像・ほかの寄り道はこれだけを使う */
export function publishedArticles(asOf: string = articlesAsOf()): Article[] {
  return ARTICLES.filter((a) => a.published <= asOf);
}

/** テーマの名前（「暮らしと家族」など） */
export const themeName = (id: ArticleThemeId): string => ARTICLE_THEMES.find((t) => t.id === id)!.name;

/** テーマで絞り込んだ一覧のアドレス（一覧ページのスクリプトが ?theme= を読む） */
export const themeHref = (id: ArticleThemeId): string => `/articles/?theme=${id}`;

/** 記事のあるテーマと、その本数（ARTICLE_THEMES の並びのまま） */
export function themeCounts(list: Article[]): { id: ArticleThemeId; name: string; count: number }[] {
  return ARTICLE_THEMES.map((t) => ({ ...t, count: list.filter((a) => a.theme === t.id).length })).filter((t) => t.count > 0);
}

/** 公開の新しい順。本文を直した日（updated）では並べ替えない。同じ日の記事は一覧（ARTICLES）の並びのまま */
export function newestFirst(list: Article[]): Article[] {
  return [...list].sort((a, b) => b.published.localeCompare(a.published));
}

/** 「2026-10-16」→「2026年10月16日」 */
export function formatDate(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  return `${y}年${m}月${d}日`;
}
