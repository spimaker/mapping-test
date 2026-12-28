from ._anvil_designer import HaveDoneTemplate
from Mapping_Test.PrivacyOptions import PRIVACY_OPTIONS, VALID_PRIVACY_VALUES, DEFAULT_PRIVACY
import anvil
import anvil.server

QUESTIONS = [
  {"question": 1, "text": "#1: join a nudist club"},
  {"question": 2, "text": "#2: be naked at home"},
  {"question": 3, "text": "#3: Hike naked"},
  {"question": 4, "text": "#4: Participate in a naked run"},
  {"question": 5, "text": "#5: Subscribe to a #naturist magazine"},
  {"question": 6, "text": "#6: Speak to your Friends about Naturism"},
  {"question": 7, "text": "#7: Leave your Naturist Magazines on your Coffee Table"},
  {"question": 8, "text": "#8: Organize a naked dinner"},
  {"question": 9, "text": "#9: Go on a Nakation"},
  {"question": 10, "text": "#10: Start a Naturist Nonlanded Club"},
  {"question": 11, "text": "#11: Go on a Naked Cruise"},
  {"question": 12, "text": "#12: Subscribe to this blog and share it"},
  {"question": 13, "text": "#13: Hang a Clothing-Option sign"},
  {"question": 14, "text": "#14: Ask for Permission to Get Naked While at Friends’"},
  {"question": 15, "text": "#15: Drive Naked"},
  {"question": 16, "text": "#16: Live entirely naked for 24 hours"},
  {"question": 17, "text": "#17: Participate in a WNBR"},
  {"question": 18, "text": "#18: Garden Naked"},
  {"question": 19, "text": "#19: Participate in nudist forums"},
  {"question": 20, "text": "#20: Participate in World Naturism Day"},
  {"question": 21, "text": "#21: Invite your friends to undress when coming to your place"},
  {"question": 22, "text": "#22: Go to Burning Man"},
  {"question": 23, "text": "#23: Plan your holiday with nudism in mind"},
  {"question": 24, "text": "#24: Organize a clothing-optional BBQ"},
  {"question": 25, "text": "#25: Negotiate #nudist time with your local gym club"},
  {"question": 26, "text": "#26: Sleep naked"},
  {"question": 27, "text": "#27: Live entirely naked for 2 full days (and 3 nights)"},
  {"question": 28, "text": "#28: Get naked as soon as you come back home"},
  {"question": 29, "text": "#29: Avoid textile beaches"},
  {"question": 30, "text": "#30: Organize naked hikes"},
  {"question": 31, "text": "#31: Stop buying swimsuits"},
  {"question": 32, "text": "#32: Participate in World Naked Gardening Day"},
  {"question": 33, "text": "#33: Create a nudism library"},
  {"question": 34, "text": "#34: Create a nudist friendly AirBnB"},
  {"question": 35, "text": "#35: Start a blog on nudism"},
  {"question": 36, "text": "#36: Live entirely naked for one week"},
  {"question": 37, "text": "#37: Go to the hotel gym naked"},
  {"question": 38, "text": "#38: Do your house chores naked"},
  {"question": 39, "text": "#39: Play a tennis match naked"},
  {"question": 40, "text": "#40: Join a naturist event at your local swimming pool"},
  {"question": 41, "text": "#41: Hang and display your nakation pictures"},
  {"question": 42, "text": "#42: Be a naked model"},
  {"question": 43, "text": "#43: Have a naked Christmas"},
  {"question": 44, "text": "#44: Feature in a Spencer Tunick installation"},
  {"question": 45, "text": "#45: Go to a naked bowling event"},
  {"question": 46, "text": "#46: Allow only nakedness on your boat"},
  {"question": 47, "text": "#47: Go skinny-dipping"},
  {"question": 48, "text": "#48: Have a walk on a beach naked at night"},
  {"question": 49, "text": "#49: Open the door naked to a delivery"},
  {"question": 50, "text": "#50: Happy Nude Year!"},
  {"question": 51, "text": "#51: Work from home naked"},
  {"question": 52, "text": "#52: Go to a costume party as Adam"},
  {"question": 53, "text": "#53: Meditate naked"},
  {"question": 54, "text": "#54: Buy a house or a caravan in a nudist resort"},
  {"question": 55, "text": "#55: Play video games naked"},
  {"question": 56, "text": "#56: Go to a naked sauna"},
  {"question": 57, "text": "#57: Go on a naked camping trip"},
  {"question": 58, "text": "#58: Chill with good music naked"},
  {"question": 59, "text": "#59: Get to a naked yoga class"},
  {"question": 60, "text": "#60: Invite your best friend to spend a day at your nudist club"},
  {"question": 61, "text": "#61: Prepare and have your breakfast naked"},
  {"question": 62, "text": "#62: Have a naked canoeing day"},
  {"question": 63, "text": "#63: Get married naked!"},
  {"question": 64, "text": "#64: Participate in a body painting event"},
  {"question": 65, "text": "#65: get an overall tan"},
  {"question": 66, "text": "#66: Play volleyball naked"},
  {"question": 67, "text": "#67: Waterski in your birthday suit"},
  {"question": 68, "text": "#68: Binge watch Netflix"},
  {"question": 69, "text": "#69: climb rocks with the bare minimum."},
  {"question": 70, "text": "#70: Film your naked activities"},
  {"question": 71, "text": "#71: Have a nudist tote bag"},
  {"question": 72, "text": "#72: Taking care of yourself (pampering)"},
  {"question": 73, "text": "#73: Visit a museum"},
  {"question": 74, "text": "#74: Move to a clothing optional gated community"},
  {"question": 75, "text": "#75: Make your home a nudist haven"},
  {"question": 76, "text": "#76: Form a naked music band"},
  {"question": 77, "text": "#77: Read a good book naked"},
  {"question": 78, "text": "#78: Participate in a naked TV show"},
  {"question": 79, "text": "#79: Wear nudist T-shirts often"},
  {"question": 80, "text": "#80: Take a bath/shower and stay naked"},
  {"question": 81, "text": "#81: Organize a naked board games event"},
  {"question": 82, "text": "#82: write a book naked"},
  {"question": 83, "text": "#83: Sail naked"},
  {"question": 84, "text": "#84: Code naked"},
  {"question": 85, "text": "#85: Fix what requires to be fixed in your home, naked"},
  {"question": 86, "text": "#86: Be a nudist friendly couch surfing host"},
  {"question": 87, "text": "#87: Go and do your shopping naked"},
  {"question": 88, "text": "#88: Have a drink at the bar"},
  {"question": 89, "text": "#89: Play a game of snooker, naked"},
  {"question": 90, "text": "#90: Bungy jump naked"},
  {"question": 91, "text": "#91: Carry video calls naked"},
  {"question": 92, "text": "#92: Learn something new naked"},
  {"question": 93, "text": "#93: Launch a membership recruitment campaign for your club"},
  {"question": 94, "text": "#94: Organize a beach cleaning event, naked"},
  {"question": 95, "text": "#95: Create a naked hikes subgroup inside the local hiking group"},
  {"question": 96, "text": "#96: Go to hot spring pools"},
  {"question": 97, "text": "#97: Get a nudist cap"},
  {"question": 98, "text": "#98: Stick a nudist bumper sticker"},
  {"question": 99, "text": "#99: Have a set of Nudist mugs"},
  {"question": 100, "text": "#100: Share the love of nudism"},
]


class HaveDone(HaveDoneTemplate):
  def __init__(self, **properties):
    self.init_components(**properties)

    # Populate dropdown from PrivacyOptions
    self.drop_down_1.items = PRIVACY_OPTIONS

    # Fetch saved answers + saved visibility from the server
    data = anvil.server.call("get_have_done_data")
    saved_answers = data.get("answers", {})
    saved_vis = data.get("visibility", DEFAULT_PRIVACY)
    self.drop_down_1.selected_value = (
        saved_vis if saved_vis in VALID_PRIVACY_VALUES else DEFAULT_PRIVACY
    )

    self.repeating_panel_1.items = [
        {
            "question": q["question"],
            "text": q["text"],
            "answer": saved_answers.get(str(q["question"])),
        }
        for q in QUESTIONS
    ]

  def save_button_click(self, **event_args):
    """This method is called when save_button is clicked."""
    payload = [
        {"question": row["question"], "answer": row["answer"]}
        for row in self.repeating_panel_1.items
        if row["answer"] is not None
    ]
    visibility = self.drop_down_1.selected_value or DEFAULT_PRIVACY
    anvil.server.call("save_have_done_answers", payload, visibility)
    anvil.Notification("Answers and privacy setting saved!").show()