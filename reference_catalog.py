"""Activity-oriented source catalog. Links are individual reading targets,
not a claim that all pages have been fetched. Raw game assets excluded."""
GROUPS={
"Getting started and clocks": "Getting_Started Day_Cycle Energy Health Weather Luck Skills Experience Professions Mastery_Cave Mastery Books Bookseller Saves",
"Farm and crops": "The_Farm Farm_Maps Farming Crops Spring_Crops Summer_Crops Fall_Crops Winter_Crops Seeds Fertilizer Sprinkler Quality_Sprinkler Iridium_Sprinkler Scarecrow Deluxe_Scarecrow Greenhouse Garden_Pot Fruit_Trees Trees Moss Grass Hay Watering_Can Hoe Axe Pickaxe Scythe Farm_Pond Meadowlands_Farm",
    "Economy and storage": "Shipping Inventory Chest Big_Chest Stone_Chest Mini-Shipping_Bin Trash Trash_Cans Recycling_Machine Backpack Shop Traveling_Cart Pierre%27s_General_Store JojaMart Blacksmith Carpenter%27s_Shop Marnie%27s_Ranch Fish_Shop The_Stardrop_Saloon Desert_Trader Island_Trader",
    "Crafting and processing": "Crafting Resources Wood Stone Hardwood Coal Fiber Copper_Bar Iron_Bar Gold_Bar Iridium_Bar Refined_Quartz Furnace Heavy_Furnace Keg Preserves_Jar Cask Dehydrator Fish_Smoker Mayonnaise_Machine Cheese_Press Oil_Maker Loom Seed_Maker Tapper Mushroom_Log Bee_House Lightning_Rod Battery_Pack Crystalarium Workbench Auto-Grabber Auto-Petter",
    "Animals and facilities": "Animals Farm_Animals Pet Horse Chicken Duck Rabbit Dinosaur Cow Goat Sheep Pig Ostrich Coop Barn Silo Stable Fish_Pond Slime_Hutch Shed Mill Well Cabin Farmhouse Furniture Flooring Wallpaper Farm_Cave",
    "Fishing and foraging": "Fishing Fish Fishing_Strategy Fishing_Pole Bait Tackle Crab_Pot Training_Rod Fiberglass_Rod Iridium_Rod Advanced_Iridium_Rod Foraging Spring_Onion Salmonberry Blackberry Artifact_Spot Beach Tide_Pools",
    "Mines combat and exploration": "Mining The_Mines Combat Monsters Weapons Rings Boots Adventurer%27s_Guild Skull_Cavern The_Desert Quarry Quarry_Mine Volcano_Dungeon Ginger_Island Golden_Walnut Island_Farmhouse Island_Field_Office Professor_Snail Dig_Site Qi%27s_Walnut_Room Journal_Scraps Trinkets Dwarvish_Translation_Guide",
    "NPCs and relationships": "Villagers Friendship Marriage Children Gifts Harvey Leah Penny Abigail Alex Elliott Emily Haley Maru Sam Sebastian Shane Caroline Clint Demetrius Dwarf Evelyn George Gus Jas Jodi Kent Krobus Leo Lewis Linus Marnie Pam Pierre Robin Sandy Vincent Willy Wizard",
    "Quests progression and collections": "Quests Bundles Community_Center Joja_Community_Development_Form Special_Orders Museum Minerals Artifacts Geode Omni_Geode Collections Achievements Perfection Secret_Notes Lost_Books Stardrops Railroad Sewer Witch%27s_Swamp Secret_Woods",
    "Cooking and customization": "Cooking Recipes Buffs Queen_of_Sauce Saloon Kitchen Refrigerator Tailoring Dyeing Hats Clothing Sewing_Machine",
"Calendar and festivals": "Calendar Days_of_the_Week Seasons Festivals Egg_Festival Flower_Dance Luau Dance_of_the_Moonlight_Jellies Stardew_Valley_Fair Spirit%27s_Eve Festival_of_Ice Feast_of_the_Winter_Star Night_Market Desert_Festival Trout_Derby SquidFest Green_Rain",
    "Crop selection and reserves": ('Parsnip Potato Cauliflower Strawberry Green_Bean Kale Rhubarb Coffee_Bean Blueberry Melon Hot_Pepper Toma'
    'to Corn Hops Starfruit Red_Cabbage Wheat Cranberries Pumpkin Yam Grape Eggplant Bok_Choy Fairy_Rose Ancie'
    'nt_Fruit Sweet_Gem_Berry Winter_Seeds Powdermelon Carrot Summer_Squash Broccoli')
}
from urllib.parse import unquote
TOPICS=tuple(dict.fromkeys(unquote(title) for group in GROUPS.values() for title in group.split()))
# Cards below are independently worded facts or original operating advice.
# Sources are actual pages consulted for this update; live data takes priority.
EXTRA=[
("Fishing Crab Pot Tackle","Crab_Pot","Bait crab pots regularly unless the selected profession removes that requirement; collect catches after checking open bag slots."),
("Fishing Crab Pot Tackle","Tackle","Fishing tackle has finite wear; re-check the actual rod and fitted equipment before attempting difficult catches."),
("Fishing Shops","Fish_Shop","Fish Shop usually trades 09:00–17:00; dry Saturdays normally have no sales. Check the current calendar and availability."),
("Fishing Recycling","Fish","An unsuccessful water location may produce a lot of junk; change water or time after observing repeated low-value catches."),
("Fishing Processing","Fish_Smoker","Smoking fish consumes coal and increases the fish's sale value; compare the actual available coal and fish before processing."),
("Farm Animals Buildings","Animals","Assign livestock only to a compatible owned building that has real unused capacity; track chores for each individual animal."),
("Farming Skills","Farming","Harvesting and animal care improve farming skill; tool proficiency and crop quality can change as the skill increases."),
("Skills Professions","Skills","Profession selection can appear after overnight skill gains. Read the actual choices and choose according to the current farm strategy."),
("Skills Mastery","Mastery_Cave","Mastery Cave becomes accessible after all five ordinary skills reach level ten; do not route there before unlocking it."),
("Community Center Bundles","Bundles","Check each bundle's actual remaining requirements and preserve needed seasonal supplies before selling surplus."),
("Community Center Bundles","Bundles","Completing an entire room grants a larger benefit; claim individual bundle rewards when available."),
("Quests Orders","Quests","Story quests can wait, whereas timed special orders need an assessment of the remaining days and feasible supply."),
("Quests Qi Progress","Qi%27s_Walnut_Room","Qi's challenge board refreshes weekly. Treat the displayed challenge, deadline and delivery or shipment method as authoritative."),
("Mining Dungeon","Skull_Cavern","Entry requires the Skull Key. Unlike regular mine progress, a cavern visit does not have elevator checkpoints; plan a safe exit and supplies."),
("Mining Dungeon","Volcano_Dungeon","A watering can can create traversable lava paths at the volcano entrance; test live terrain and water capacity."),
("Ginger Island Unlock","Golden_Walnut","Golden Walnuts purchase island access and services; compare actual unlock offers before spending these limited rewards."),
("Ginger Island Shelter","Island_Farmhouse","After obtaining and repairing the island farmhouse, sleeping and shipping on the island become available."),
("Ginger Island Museum","Island_Field_Office","Rescue the field researcher before planning fossil donations. Keep unsubmitted fossils until their actual use is checked."),
("Ginger Island Notes","Journal_Scraps","Read collected island scraps as clues; avoid treating a remembered hint as proof of a walkable route or completed puzzle."),
("Ginger Island Trade","Island_Trader","The island trader uses item barter rather than gold. Check actual exchange ingredients and reserve quantities."),
("Weather Trees Moss","Trees","Moss can be collected without sacrificing a mature tree. Observe the object and choose a suitable tool before felling it."),
("Festival Calendar","Trout_Derby","The summer fishing mini-festival occurs on days 20–21; check the live special conditions and preserve reward tokens."),
("Festival Calendar","Night_Market","Winter's Night Market runs on days 15–17. Unlike closed-map festivals, the ordinary clock and animal chores continue."),
("Festival Calendar","Festivals","During festival days, villagers may be unavailable at routine destinations. Check live NPC and door information before planning errands."),
("Festival Desert","Desert","Desert access depends on bus restoration; the Desert Festival occurs Spring 15–17 when the relevant area is accessible."),
("Cooking Kitchen","Cooking","The first farmhouse kitchen upgrade permits cooking; recipes use eligible ingredients in the backpack or connected fridge storage."),
("Cooking Buffs","Buffs","Food and drink effects can replace existing effects in their own groups. Check active buffs and avoid unnecessary consumption."),
("Economy Shipping","Shipping","A shipment converts goods into gold after overnight processing. Distinguish confirmed bin contents from an immediate shop sale."),
("Economy Traveling Cart","Traveling_Cart","Check the traveling cart on Fridays and Sundays if a useful rare or seasonal item is needed; prices and limited stock vary."),
("Inventory Trash","Trash_%28item%29","Ordinary Trash has zero sale value but can become useful materials via recycling. Discard it only under a justified space shortage."),
("Inventory Recycling","Trash","Ordinary fishing junk is often recyclable. Keep it when storage is available and a future processing use is plausible."),
("Inventory Trash Can","Trash_Cans","Trash-can upgrades recover part of the deleted item's monetary value; do not mistake scrap proceeds for the item's normal sale price."),
("Inventory Management","Inventory","The toolbar is only the currently active inventory row. Use unlocked backpack rows and compatible stack consolidation before discarding anything."),
("Artisan Processing","Artisan_goods","Artisan equipment takes time to process input goods; compare expected future sales against immediate cash needs and actual machine capacity."),
("Farm Fish Pond","Farm_Pond","Farm water can be used to refill a watering can and to support suitably placed crab pots; confirm the actual water tile."),
("Social Customization","Tailoring","Tailoring and footwear customization require actual materials and an accessible sewing interface; preserve rare inputs until eligible options are known."),
("Museum Exploration","Lost_Books","Artifact spots and other exploration activities may yield library books; preserve relevant clues and read available information at the museum."),
]
