/* Site settings. See docs/WEBSITE-BACKEND.md.
 *
 * apiBase: address of the LFC backend that receives website forms and passes them to Breeze,
 *          for example 'https://api.lakelandfamilychurch.com'. No trailing slash.
 *          Leave it empty and the forms stay in mock-up mode: nothing is sent anywhere.
 *
 * Nothing secret ever goes in this file. The Breeze key lives only on the backend.
 */
window.LFC_CONFIG = {
  apiBase: '',
  contactEmail: 'admin@lakelandfamilychurch.com'
};
