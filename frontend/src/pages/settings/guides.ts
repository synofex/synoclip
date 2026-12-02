// Setup guides copied from the current app (web/index.html, PUB_GUIDE and OWN_GUIDE) by a script.
// The steps hold fixed markup (bold words, links) from this file, never anything a person typed.
/** Register this server's app: [console link, console name, steps, note]. */
export const SERVER_GUIDE: Record<string, [string, string, string[], string]> = {
 "youtube": [
  "https://console.cloud.google.com/apis/credentials",
  "Google Cloud",
  [
   "Create a project and turn on <b>YouTube Data API v3</b>.",
   "Create an <b>OAuth client ID</b> of type <b>Web application</b>.",
   "Add the address below under <b>Authorised redirect URIs</b>.",
   "Paste its Client ID and Client secret here."
  ],
  "Until Google verifies your app, people see a warning when they connect, and uploads stay private."
 ],
 "instagram": [
  "https://developers.facebook.com/apps",
  "Meta for Developers",
  [
   "Create a <b>Business</b> app and add <b>Instagram</b> (API setup with Instagram login).",
   "Under <b>Business login settings</b>, add the address below as a redirect URL.",
   "Paste the <b>Instagram app ID</b> and <b>Instagram app secret</b> here."
  ],
  "Only needed for the Instagram login: Continue with Facebook uses the Facebook app. Works with Creator and Business Instagram accounts. Until Meta reviews your app, only accounts you add as testers can connect."
 ],
 "tiktok": [
  "https://developers.tiktok.com/apps",
  "TikTok for Developers",
  [
   "Create an app and add <b>Login Kit</b> and <b>Content Posting API</b> with Direct Post turned on.",
   "Add the address below as a redirect URI, with the scopes <b>user.info.basic</b> and <b>video.publish</b>.",
   "Paste the Client key and Client secret here."
  ],
  "Until TikTok reviews your app, clips are posted as private: only the account owner sees them."
 ],
 "facebook": [
  "https://developers.facebook.com/apps",
  "Meta for Developers",
  [
   "Create a <b>Business</b> app and add <b>Facebook Login for Business</b>.",
   "Under <b>Facebook Login settings</b>, add the address below as a <b>Valid OAuth Redirect URI</b>.",
   "Request the permissions <b>pages_show_list</b>, <b>pages_read_engagement</b>, <b>pages_manage_posts</b>, <b>read_insights</b> and <b>business_management</b> (finds Pages in a Business portfolio).",
   "For Instagram too (Continue with Facebook): add the Instagram product with <b>API setup with Facebook login</b>, and the permissions <b>instagram_basic</b> and <b>instagram_content_publish</b>.",
   "Paste the <b>App ID</b> and <b>App secret</b> (App settings, Basic) here."
  ],
  "Every Facebook Page you choose while connecting becomes its own posting account. Clips are uploaded as files, so this works from your own computer too: Meta allows http://localhost addresses while the app is in development (set SYNOFEX_PUBLIC_URL=http://localhost:8765). Until Meta reviews the app, only people with a role on it can connect."
 ],
 "bilibili": [
  "https://open.bilibili.com/",
  "the Bilibili Open Platform",
  [
   "Sign up as a developer at <b>open.bilibili.com</b> (Bilibili checks the company or person first) and create a <b>web</b> app.",
   "Ask for the permissions <b>account info</b> and <b>video submission</b> (稿件管理).",
   "Add the address below as the app's <b>callback address</b>.",
   "Paste the <b>Client ID</b> and <b>App secret</b> here."
  ],
  "Bilibili reviews every video before it is public."
 ]
};
/** Register your own app: [console link, steps, note]. */
export const OWN_GUIDE: Record<string, [string, string[], string]> = {
 "youtube": [
  "https://console.cloud.google.com/apis/credentials",
  [
   "Open Google Cloud and create a project (any name).",
   "In <b>APIs &amp; Services, Library</b>, turn on <b>YouTube Data API v3</b>.",
   "Open the <b>OAuth consent screen</b>: choose <b>External</b>, give the app a name and your email, add the permissions below, and add your own Google account under <b>Test users</b>.",
   "In <b>Credentials</b>, create an <b>OAuth client ID</b> of type <b>Web application</b> and paste the redirect URI below under <b>Authorised redirect URIs</b>.",
   "Copy the <b>Client ID</b> and <b>Client secret</b> into the boxes below."
  ],
  "While your Google app is in Testing, Google shows a warning when you connect: that is normal for your own app. Google allows about 6 uploads a day per app unless you ask it for more."
 ],
 "instagram": [
  "https://developers.facebook.com/apps",
  [
   "Open Meta for Developers and create an app of type <b>Business</b>.",
   "Add the <b>Instagram</b> product and choose <b>API setup with Instagram login</b>.",
   "In <b>Business login settings</b>, paste the redirect URI below.",
   "Under <b>App roles</b>, add your Instagram account as an <b>Instagram tester</b>, then accept the invite in the Instagram app.",
   "Copy the <b>Instagram app ID</b> and <b>Instagram app secret</b> (from the Instagram product, not the Facebook app ID)."
  ],
  "Your Instagram account must be a Creator or Business account."
 ],
 "tiktok": [
  "https://developers.tiktok.com/apps",
  [
   "Open TikTok for Developers, then <b>Manage apps</b>, and connect a new app.",
   "Add <b>Login Kit</b> and <b>Content Posting API</b>, and turn on <b>Direct Post</b>.",
   "Paste the redirect URI below, and ask for the permissions below.",
   "Copy the <b>Client key</b> and <b>Client secret</b> into the boxes below."
  ],
  "Until TikTok reviews your app, clips are posted as private: only you can see them."
 ],
 "facebook": [
  "https://developers.facebook.com/apps",
  [
   "Open Meta for Developers and create an app of type <b>Business</b>.",
   "Add <b>Facebook Login for Business</b>.",
   "In its settings, paste the redirect URI below as a <b>Valid OAuth Redirect URI</b>.",
   "Ask for the permissions below.",
   "To post on Instagram with this app too (Continue with Facebook), add the <b>Instagram</b> product with <b>API setup with Facebook login</b> and ask for <b>instagram_basic</b> and <b>instagram_content_publish</b>.",
   "Copy the <b>App ID</b> and <b>App secret</b> (App settings, Basic) into the boxes below."
  ],
  "While the app is in development, only people with a role on it (you) can connect. Every Page you choose becomes its own posting account."
 ],
 "bilibili": [
  "https://open.bilibili.com/",
  [
   "Sign up as a developer at <b>open.bilibili.com</b> and create a <b>web</b> app.",
   "Ask for the permissions below, and paste the redirect URI below as the callback address.",
   "Copy the <b>Client ID</b> and <b>App secret</b> into the boxes below."
  ],
  "Bilibili checks developer accounts before apps work. Every video is reviewed by Bilibili before it is public."
 ]
};
