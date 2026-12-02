# Connect YouTube, Instagram, TikTok and Facebook

To post for you, Syno Clips needs an app registered with each platform, in that platform's developer console. You do
this once per platform, then paste the app's two values into **Settings → Integrations → (platform)**. They are kept
on this computer and never shown again. After that you click **Connect** and sign in with your own account.

`<your address>` below is `SYNOFEX_PUBLIC_URL` (on your own computer `http://localhost:8765`; Settings, Integrations
shows the exact address to copy). The return addresses (paste these exactly):

| Platform | Redirect / callback URL |
|---|---|
| YouTube (Google) | `https://<your address>/oauth/youtube/callback` |
| Instagram | `https://<your address>/oauth/instagram/callback` |
| TikTok | `https://<your address>/oauth/tiktok/callback` |
| Facebook | `https://<your address>/oauth/facebook/callback` |

Some consoles also ask for a privacy policy and terms page, a logo and a support email before an app can be published
to everyone. An app that only you use, left in testing or development mode, does not need to be published.

---

## 1. YouTube (Google Cloud), the most important one

1. Go to **console.cloud.google.com** and create a project, for example "Syno Clips".
2. **APIs & Services → Library**: enable **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform):
   - User type: **External**. App name "Syno Clips", support email, logo, home page `https://<your address>`,
     privacy and terms links, authorised domain (your own domain).
   - Scopes: add `youtube.upload` and `youtube.readonly`.
4. **Credentials → Create credentials → OAuth client ID**: type **Web application**.
   - Authorised redirect URI: `https://<your address>/oauth/youtube/callback`
5. Copy the **Client ID** and **Client secret**, then paste them in Settings → Integrations → YouTube.
6. **Publish the app.** While it is in "Testing", only up to 100 Google accounts you list under "Test users" can
   connect (good for trying it now). For everyone, click **Publish app** and complete **Google's verification**:
   `youtube.upload` is a sensitive scope, so Google reviews the app. Expect a short demo video of the connect and
   upload flow and a few days to weeks.
7. Quota: the YouTube API allows about 6 uploads a day per project by default (10,000 units; one upload costs about
   1,600). For many users, request a **quota increase** in the console (YouTube API Services, audit form).

## 2. Instagram (Meta for Developers)

There are two ways in. Users see the easy one first.

### The easy way: Continue with Facebook (same Meta app as Facebook Pages)

Most Instagram professional accounts are linked to a Facebook Page. With this way the user presses the blue
**Continue with Facebook** button, signs in with the Facebook account that manages that Page, and picks the Page.
Every chosen Page that has an Instagram professional account linked becomes one Instagram account in Syno Clips.
No Instagram app ID is needed and no new redirect address: it uses the **Facebook app** (section 3) and its redirect
`https://<your address>/oauth/facebook/callback`.

In the Meta app (the one used for Facebook Pages):

1. Add the use case **"Manage messaging & content on Instagram"**, or the product **Instagram** with
   **"API setup with Facebook login"**.
2. Add the permissions `instagram_basic` and `instagram_content_publish` (plus `pages_show_list`, which the Facebook
   Pages setup already has; `pages_read_engagement` and `business_management` help find Pages but are not required).
3. In development mode only people with a role on the app (**App roles → Roles**) can connect. For everyone, submit
   **App Review** for `instagram_basic` and `instagram_content_publish` (one review together with the Facebook ones).

What the user needs: an Instagram **Professional account** (Creator or Business) **linked to a Facebook Page** they
manage (Page settings → Linked accounts → Instagram), and a Page role that can create content. If none of their Pages
has an Instagram account linked, Connect says so and explains how to link one.

How it works: Syno Clips asks for `instagram_basic, instagram_content_publish, pages_show_list,
pages_read_engagement, business_management`. Only the first three are required; extra or missing optional permissions
never stop it. It keeps a long-lived sign-in, finds the Pages (including business-owned ones, like Facebook does) with
their `instagram_business_account`, and saves each linked Instagram account with that Page's token (Page tokens made
this way don't expire). Reels are posted through `graph.facebook.com` (`/{ig-user-id}/media`, then `media_publish`).
The account is saved under the same id as the Instagram login uses for that Instagram account, so connecting the same
account both ways never makes two: the newest connection replaces the older one. If the Facebook app is removed or
replaced, these accounts are marked "Reconnect needed", like Facebook Pages.

### The alternative: Instagram login (its own Instagram app ID)

Shown under the blue button as **"Or connect with Instagram login"**.

1. Go to **developers.facebook.com**, then **My Apps → Create app** (type **Business**).
2. Add the product **Instagram** and choose **"API setup with Instagram login"** (Instagram Business Login).
3. In Instagram → **Business login settings**: add the redirect URI
   `https://<your address>/oauth/instagram/callback`.
4. Copy the **Instagram app ID** and **Instagram app secret** (in the Instagram product settings, not the Facebook
   app ID), then paste them in Settings → Integrations → Instagram.
5. Permissions used: `instagram_business_basic`, `instagram_business_content_publish`. In development mode only
   people with a role on the app (add them under **App roles → Instagram testers**) can connect. For everyone, submit
   **App Review** for those two permissions and complete **Business verification**.
6. Users need an Instagram **Professional account** (Creator or Business). Personal accounts can't publish via API.

## 3. Facebook Pages (same Meta app, or a separate one)

1. In the Meta app, add **Facebook Login for Business**.
2. Valid OAuth redirect URI: `https://<your address>/oauth/facebook/callback`.
3. Copy the **App ID** and **App secret** (App settings → Basic), then paste them in Settings → Integrations → Facebook.
4. Permissions used: `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `read_insights` and
   `business_management` (only to find Pages owned by a Business portfolio, which Facebook otherwise leaves out), which go
   through **App Review** and **Business verification** to work for all users.

## 4. TikTok (TikTok for Developers)

1. Go to **developers.tiktok.com**, then **Manage apps → Connect an app**.
2. Add products **Login Kit** and **Content Posting API** (turn on **Direct Post**).
3. Redirect URI: `https://<your address>/oauth/tiktok/callback`. Add the website URL, privacy and terms.
4. Scopes: `user.info.basic`, `video.publish`.
5. Copy the **Client key** and **Client secret**, then paste them in Settings → Integrations → TikTok.
6. Submit the app for **review**. Until **Direct Post** is approved (TikTok audits it), posts made through the API
   are private (visible only to the creator). Plan a few days to weeks.

---

## Your own app, in Settings

In **Settings → Integrations → (platform)**:

1. When the platform isn't ready, its tile reads **"Add your app"**.
2. The drawer shows short steps (the same as sections 1 to 4 above, in plain words), the **exact redirect URI** to
   paste into the platform's console (with a Copy button), and the **permissions** to ask for.
3. The user pastes the app's ID and secret and presses **Save**, then **Connect**. **Check keys** asks YouTube, TikTok
   or Facebook whether the id and secret are right (Instagram can only be checked by connecting).
4. While the user's own app is in development/testing on the platform, only the user (added as a tester or test user)
   can connect it, which is exactly what one person needs.

How it works on the server:

- Stored in the user's own folder (`users/<user>/apps.json`, file mode 600 where the system allows it). The secret is
  never sent back to any page or written to a log; the page only sees "secret saved" and a short hint of the id.
- **Which app is used:** the user's own when they saved one, otherwise the server's. The choice is made when Connect is
  pressed and kept in the one-time sign-in state, which is tied to that user: another user cannot finish it, and if
  the app is changed or removed meanwhile the sign-in is refused. The connected account records which app it used, and
  every later token refresh uses that same app, looked up by the account's owner.
- **Removing or replacing** a user's own app (a different id) marks the accounts connected through it **"Reconnect
  needed"**. They are never moved to the server's app silently; posting to them stops with a clear message until the
  user presses Reconnect. Changing only the secret of the same app keeps the accounts working.
- Routes (signed-in users, not API keys): `GET /api/my-apps`, `PUT /api/my-apps/{platform}`,
  `DELETE /api/my-apps/{platform}`, `POST /api/my-apps/{platform}/test`.
- The redirect URIs are the same ones listed at the top, built from `SYNOFEX_PUBLIC_URL`.

---

## Test connection

Each linked account has a **Test connection** button (and each platform a **Test all**), and the test also runs right
after Connect. It only reads: it renews the sign-in through the same app uploads use, then asks the platform harmless
questions. Nothing is posted and no upload is started.

- **YouTube**: the sign-in renews; Google's token info shows `youtube.upload` (or a broader YouTube scope); the channel
  exists and is set up.
- **Instagram**: the account answers `/me`, is a Creator or Business account, and the daily posting limit is readable
  (posts left today are shown). Accounts added with Continue with Facebook are checked on `graph.facebook.com`: the
  Instagram account answers with the Page token, it is still linked to the Page, `instagram_basic`,
  `instagram_content_publish` and `pages_show_list` are granted, the Page role allows creating content, and the posting
  limit is readable.
- **Facebook**: the Page token works; the granted permissions include `pages_show_list`, `pages_read_engagement` and
  `pages_manage_posts` (from the person's own sign-in, kept since this version, or else `debug_token` with the app's
  token); the person's Page role allows creating content.
- **TikTok**: the sign-in renews with `video.publish`; the creator check answers. An app TikTok hasn't reviewed yet
  passes with a notice that posts will be private.

Only a **missing required** permission fails a test. Extra permissions are fine; a missing optional one
(`youtube.readonly`, `read_insights`) only means view counts won't show. When something is wrong the pop-up says what,
why, the numbered steps to fix it, links to the right console page and, where it helps, a Reconnect button. Posts
that fail for the same reasons show the same explanation; permanent problems (permissions, the wrong app, a sign-in
that ended) stop at once instead of being retried, while network trouble, platform errors and daily limits are tried
again later. Route: `POST /api/accounts/{id}/test` (owner only, 10 per 10 minutes, not with API keys).

---

## The fastest way to start posting

1. **YouTube** in Testing mode: add yourself as a test user and connect at once.
2. **Instagram + Facebook**: one Meta app covers both; in development mode it works for you as the app's owner.
3. **TikTok**: until TikTok reviews the app, posts made through it are private.

Clips can always be **downloaded** and posted by hand.
