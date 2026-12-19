/**
 * Check whether the user is logged in
 * @returns {boolean}
 */
export function isAuthenticated() {
  const token = localStorage.getItem("access_token");
  return !!token;
}

/**
 * Get the access token from localStorage
 * @returns {string|null}
 */
export function getAccessToken() {
  return localStorage.getItem("access_token");
}

/**
 * Get the user email from localStorage
 * @returns {string|null}
 */
export function getUserEmail() {
  return localStorage.getItem("login_email");
}

/**
 * Log the user out - only clears localStorage (use when no API call is needed)
 */
export function logout() {
  localStorage.removeItem("access_token");
  localStorage.removeItem("login_email");
}

/**
 * Log the user out and call the logout API
 * @returns {Promise<void>}
 */
export async function logoutWithAPI() {
  const token = getAccessToken();
  
  if (token) {
    try {
      const apiURL = import.meta.env.VITE_API_URL;
      await fetch(`${apiURL}/logout`, {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${token}`,
          "Content-Type": "application/json",
        },
      });
    } catch (error) {
      console.error("Error calling logout API:", error);
    }
  }
  
  logout();
}
